"""市場訊號（網頁 /signals）：把資料庫的事件整理成一條條可篩選的訊號。全部規則計算，不經 AI。

- 來源：events 表全部類別（面板機型、面板廠、平台、產業）；回溯資料、待確認（E）不列。
- 標籤：先依類別給一個，再用 TAG_RULES 關鍵字表補上；都沒有時是「其他」。
- 可信度沿用資料庫等級（A 官方、B 實測評測、C 媒體轉述、D 傳聞），不另外推論。
- 新鮮度依蒐集到的時間：今天、3 天內、本週、兩週內、較舊。
"""
from __future__ import annotations

import json
import re
from urllib.parse import quote
from datetime import datetime, timedelta, timezone

from . import archive, derive, report
from .zh import display_title, to_zh_tw
from .archive import TZ

CATS = {"panel": "競品機型", "fab": "面板廠", "platform": "平台技術", "industry": "產業"}
CAT_TAG = {"panel": "Competitor-Product", "fab": "SupplyChain", "platform": "Standard-Event", "industry": "Standard-Event"}
TAGS = ["Panel", "IC", "Optical", "ME-FormFactor", "SupplyChain", "Competitor-Product", "Standard-Event", "其他"]
TAG_LABEL = {"Panel": "面板", "IC": "IC", "Optical": "光學", "ME-FormFactor": "機構外型", "SupplyChain": "供應鏈",
             "Competitor-Product": "競品", "Standard-Event": "標準與活動", "其他": "其他"}
# 關鍵字（不分大小寫）。只是把訊號分堆方便看，不是事實判斷。
TAG_RULES = {
    "Panel": ["oled", "lcd", "mini-led", "miniled", "mini led", "tandem", "ltpo", "ltps", "igzo", "oxide", "面板", "panel",
              "qd-oled", "woled", "ips", "va"],
    "IC": ["tcon", "t-con", "timing controller", "ddic", "driver ic", "驅動 ic", "驅動ic", "驅動晶片", "edp", "psr",
           "panel replay", "touch ic", "觸控 ic"],
    "Optical": ["reflection", "反射", "privacy", "防窺", "polarizer", "偏光", "coe", "color filter on", "nits", "亮度",
                "hdr", "anti-glare", "霧面", "matte"],
    "ME-FormFactor": ["thin", "薄", "bezel", "邊框", "foldable", "折疊", "摺疊", "hinge", "轉軸", "dual-screen", "雙螢幕",
                      "rollable", "捲軸"],
    "SupplyChain": ["fab", "產線", "量產", "capacity", "產能", "出貨", "shipment", "供應", "supply", "訂單", "order"],
    "Standard-Event": ["vesa", "displayhdr", "displayport", "ces", "computex", "標準", "standard", "發表會", "展"],
}
CONF_LABEL = {"A": "A 官方", "B": "B 實測評測", "C": "C 媒體轉述", "D": "D 傳聞"}
DAYS = [7, 30, 90, 0]  # 0＝不限


def _hit(word: str, low: str) -> bool:
    """英文字要整個字對上（ips 不算 chips、thin 不算 nothing），中文直接找。"""
    if word.isascii():
        return re.search(r"(?<![a-z])" + re.escape(word.strip()) + r"(?![a-z])", low) is not None
    return word in low


def tags_for(category: str, text: str) -> list[str]:
    low = (text or "").lower()
    out = [CAT_TAG[category]] if category in CAT_TAG else []
    for tag, words in TAG_RULES.items():
        if tag not in out and any(_hit(w, low) for w in words):
            out.append(tag)
    return out or ["其他"]


def freshness(at: datetime, now: datetime) -> tuple[str, str]:
    """回傳（文字, class）。"""
    days = (now - at).total_seconds() / 86400
    if at.astimezone(TZ).date() == now.astimezone(TZ).date():
        return "今天", "f0"
    if days <= 3:
        return "3 天內", "f3"
    if days <= 7:
        return "本週", "f7"
    if days <= 14:
        return "兩週內", "f14"
    return "較舊", "fold"


def _at(s: str | None) -> datetime | None:
    try:
        d = datetime.fromisoformat(s or "")
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def build(db, by_key: dict, now: datetime) -> list[dict]:
    """全部訊號，新到舊。by_key：機型 key → PanelRecord（已套更正）。"""
    out = []
    for e in db.conn.execute("SELECT * FROM events ORDER BY id DESC"):
        conf = (e["confidence"] or "").upper()
        if conf == "E" or e["category"] not in CATS:
            continue
        try:
            p = json.loads(e["payload"])
        except ValueError:
            continue
        at = _at(e["created_at"])
        if not at:
            continue
        cat, link, supplier, brand, bm, fst, title_orig = e["category"], "", "", "", "", "", ""
        if cat == "panel":
            if p.get("tag") == "backfill":
                continue
            rec = by_key.get((p.get("record") or {}).get("key") or "")
            if rec is None or rec.confidence.value == "E":
                continue
            s = rec.spec
            name = f"{s.brand or ''} {s.model or ''}".strip()
            brand, bm = s.brand or "", rec.key
            kind = archive.KIND_LABEL.get(e["kind"], e["kind"])
            title = f"{kind}：{name}"
            changes = p.get("changes") or {}
            if changes and e["kind"] != "new":
                summary = "；".join(f"{report.FIELD_LABELS.get(f, f)}：{report._fmt(v[0]) or '—'} → {report._fmt(v[1]) or '—'}"
                                   for f, v in changes.items() if isinstance(v, (list, tuple)) and len(v) == 2)[:240]
            else:
                bits = [f"{s.size_inch}\"" if s.size_inch else "", s.panel_tech or "",
                        f"{s.res_w}×{s.res_h}" if s.res_w and s.res_h else "", f"{s.refresh_hz}Hz" if s.refresh_hz else "",
                        f"{s.sdr_nits} nits" if s.sdr_nits else ""]
                summary = " ".join(b for b in bits if b)
            supplier = report.canonical_maker(rec.maker or s.panel_maker or "")
            text = " ".join([title, summary, s.panel_tech or "", s.backplane or "", s.surface or "",
                             " ".join(s.low_power_tech or []), " ".join(s.display_power_tech or [])])
            link = "/model?k=" + quote(rec.key, safe="")
            conf = rec.source_of("panel_tech").conf.value if s.panel_tech else rec.confidence.value
        elif cat == "fab":
            fp, fst, _ = derive.clean_fab(p, e["kind"], e["created_at"])
            supplier = report.canonical_maker(fp.get("maker") or "")
            status = report.FAB_STATUS.get(fst, fst)
            title = " ".join(x for x in [supplier, fp.get("fab_site") or "", fp.get("generation") or "",
                                         fp.get("technology") or "", status] if x)
            summary = to_zh_tw(fp.get("summary") or "")
            title = to_zh_tw(title)
            text = title + " " + summary + " fab"
        elif cat == "platform":
            supplier = p.get("vendor") or ""
            title = to_zh_tw(" ".join(x for x in [supplier, p.get("tech_name") or ""] if x) or "平台技術")
            summary = to_zh_tw(p.get("summary") or "")
            text = title + " " + summary
        else:
            orig = p.get("title") or "產業消息"
            title, title_orig = display_title(orig, p.get("title_zh"))
            summary = to_zh_tw(p.get("note") or "")
            text = title + " " + summary + " " + orig
        title, summary, supplier = str(title or ""), str(summary or ""), str(supplier or "")
        fr, fc = freshness(at, now)
        out.append({"id": e["id"], "iso": at.isoformat(), "date": at.astimezone(TZ).strftime("%Y-%m-%d"),
                    "age": (now - at).total_seconds() / 86400, "cat": cat, "cat_label": CATS[cat],
                    "tags": tags_for(cat, text), "title": title[:160], "title_orig": title_orig[:160],
                    "summary": summary[:300],
                    "conf": conf if conf in CONF_LABEL else "C", "supplier": supplier,
                    "fresh": fr, "fresh_c": fc, "src": e["source_name"] or "", "url": archive.safe_url(e["source_url"]),
                    "link": link, "brand": brand, "brand_model": bm, "fab_status": fst,
                    "x": " ".join([text, supplier, e["source_name"] or ""]).lower()})
    return out


DEFAULT_DAYS = 7
REVIEW_PAGE = 10  # DI-112：傳聞對答案每頁 10 則（以前一次列 50 則、其餘看不到）


def query(items: list[dict], q: dict) -> dict:
    """依網址參數篩選：cat、conf、tag、days（7/30/90/0）、sup、q。回傳 {items, total, counts, args}。"""
    cat = q.get("cat", "") if q.get("cat", "") in CATS else ""
    conf = "".join(c for c in q.get("conf", "").upper() if c in CONF_LABEL)
    tag = q.get("tag", "") if q.get("tag", "") in TAGS else ""
    try:  # DI-112（12-29）：預設 7 天，和首頁「看全部市場訊號」同一個期間；下拉仍可選 30／90／不限
        days = int(q.get("days", str(DEFAULT_DAYS)))
    except ValueError:
        days = DEFAULT_DAYS
    days = days if days in DAYS else DEFAULT_DAYS
    sup = q.get("sup", "").strip()[:60]
    words = [w for w in re.split(r"\s+", q.get("q", "").strip().lower()[:100]) if w]
    pool = [s for s in items if not days or s["age"] <= days]
    counts = {"cat": {}, "tag": {}, "conf": {}}
    for s in pool:
        counts["cat"][s["cat"]] = counts["cat"].get(s["cat"], 0) + 1
        counts["conf"][s["conf"]] = counts["conf"].get(s["conf"], 0) + 1
        for t in s["tags"]:
            counts["tag"][t] = counts["tag"].get(t, 0) + 1
    hit = [s for s in pool if (not cat or s["cat"] == cat) and (not conf or s["conf"] in conf)
           and (not tag or tag in s["tags"]) and (not sup or sup.lower() == s["supplier"].lower())
           and all(w in s["x"] for w in words)]
    sups = sorted({s["supplier"] for s in pool if s["supplier"]}, key=str.lower)
    return {"items": hit, "total": len(hit), "counts": counts, "suppliers": sups,
            "args": {"cat": cat, "conf": conf, "tag": tag, "days": days, "sup": sup, "q": " ".join(words)}}


def recent_count(items: list[dict], days: int = 7) -> int:
    return sum(1 for s in items if s["age"] <= days)


# ---------------------------------------------------------------- Batch 2B：週報對答案（傳聞人工標記）
# 閉環：資料 → 猜（D 傳聞）→ 對答案（人工標「已證實／已推翻」）→ 調參數（本批不做，只提示）。
# 標記存在 NAS 狀態目錄 rumor_review.json（以訊號 id 為鍵），不改 events、原始資料與資料庫。
REVIEW_LABEL = {"confirmed": "已證實", "refuted": "已推翻"}
RUMOR_DUE_DAYS = 30  # I56：資料沒有到期日欄位，一律用「傳聞蒐集日期 + 30 天」當到期日
SOURCE_MIN_SAMPLE = 5  # I53：已標記少於 5 則的來源，比率旁註明「樣本少」
NO_SOURCE = "（未註明來源）"


def is_rumor(s: dict) -> bool:
    return s.get("conf") == "D"


def source_of(s: dict) -> str:
    """I53 來源：訊號的來源名稱（src），沒有就用供應商，都沒有歸到「未註明來源」。"""
    return (s.get("src") or "").strip() or (s.get("supplier") or "").strip() or NO_SOURCE


def clean_reviews(raw) -> dict:
    """rumor_review.json 讀進來的內容只留格式正確的：{訊號 id 字串: {"mark": confirmed|refuted, "at": ...}}。"""
    out = {}
    for k, v in (raw or {}).items() if isinstance(raw, dict) else []:
        if isinstance(v, dict) and v.get("mark") in REVIEW_LABEL and str(k).isdigit():
            out[str(k)] = v
    return out


def due_date(s: dict, days: int = RUMOR_DUE_DAYS) -> str:
    try:
        d = datetime.strptime(s["date"], "%Y-%m-%d")
    except (KeyError, ValueError):
        return ""
    return (d + timedelta(days=days)).strftime("%Y-%m-%d")


def overdue(items: list[dict], reviews: dict, days: int = RUMOR_DUE_DAYS) -> list[dict]:
    """I56：到期（蒐集後超過 days 天）仍未標記的傳聞，最久的在前。已證實、已推翻的不列。"""
    out = [dict(s, due=due_date(s, days), over=int(s["age"] - days)) for s in items
           if is_rumor(s) and s["age"] > days and str(s["id"]) not in reviews]
    return sorted(out, key=lambda s: -s["age"])


def source_errors(items: list[dict], reviews: dict) -> dict:
    """I53：依人工標記統計各來源的錯誤率（已推翻 ÷ 已標記）。沒有標記的來源不算比率；整體沒有標記＝樣本不足。"""
    by_id = {str(s["id"]): s for s in items}
    rows: dict[str, dict] = {}
    for sid, rv in reviews.items():
        s = by_id.get(sid)
        if s is None:  # 訊號已不在目前資料（例如被排除），不計
            continue
        r = rows.setdefault(source_of(s), {"src": source_of(s), "marked": 0, "refuted": 0, "confirmed": 0})
        r["marked"] += 1
        r["refuted" if rv["mark"] == "refuted" else "confirmed"] += 1
    unmarked: dict[str, int] = {}
    for s in items:
        if is_rumor(s) and str(s["id"]) not in reviews:
            unmarked[source_of(s)] = unmarked.get(source_of(s), 0) + 1
    out = []
    for r in rows.values():
        r["rate"] = r["refuted"] / r["marked"]
        r["rate_txt"] = f"{r['rate'] * 100:.0f}%"
        r["small"] = r["marked"] < SOURCE_MIN_SAMPLE
        r["unmarked"] = unmarked.get(r["src"], 0)
        out.append(r)
    out.sort(key=lambda r: (-r["rate"], -r["marked"], r["src"].lower()))
    pending = sorted(({"src": k, "unmarked": n} for k, n in unmarked.items() if k not in rows),
                     key=lambda r: (-r["unmarked"], r["src"].lower()))
    total = sum(r["marked"] for r in out)
    return {"rows": out, "no_mark": pending, "total": total, "enough": total > 0,
            "note": "" if total else "樣本不足：還沒有任何傳聞被標記「已證實」或「已推翻」，不計算錯誤率。"}


def review_view(items: list[dict], reviews: dict, days: int = RUMOR_DUE_DAYS) -> dict:
    """/signals 對答案區塊：傳聞數、已標記數、到期提醒、來源錯誤率。"""
    reviews = clean_reviews(reviews)
    rumors = [s for s in items if is_rumor(s)]
    marked = [s for s in rumors if str(s["id"]) in reviews]
    return {"rumors": len(rumors), "marked": len(marked),
            "confirmed": sum(1 for s in marked if reviews[str(s["id"])]["mark"] == "confirmed"),
            "refuted": sum(1 for s in marked if reviews[str(s["id"])]["mark"] == "refuted"),
            "overdue": overdue(items, reviews, days), "sources": source_errors(items, reviews), "days": days,
            "marks": {sid: dict(rv, label=REVIEW_LABEL[rv["mark"]]) for sid, rv in reviews.items()}}
