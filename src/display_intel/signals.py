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
from datetime import datetime, timezone

from . import archive, derive, report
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
        cat, link, supplier, brand, bm, fst = e["category"], "", "", "", "", ""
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
            summary = fp.get("summary") or ""
            text = title + " " + summary + " fab"
        elif cat == "platform":
            supplier = p.get("vendor") or ""
            title = " ".join(x for x in [supplier, p.get("tech_name") or ""] if x) or "平台技術"
            summary = p.get("summary") or ""
            text = title + " " + summary
        else:
            title = p.get("title") or "產業消息"
            summary = p.get("note") or ""
            text = title + " " + summary
        title, summary, supplier = str(title or ""), str(summary or ""), str(supplier or "")
        fr, fc = freshness(at, now)
        out.append({"id": e["id"], "iso": at.isoformat(), "date": at.astimezone(TZ).strftime("%Y-%m-%d"),
                    "age": (now - at).total_seconds() / 86400, "cat": cat, "cat_label": CATS[cat],
                    "tags": tags_for(cat, text), "title": title[:160], "summary": summary[:300],
                    "conf": conf if conf in CONF_LABEL else "C", "supplier": supplier,
                    "fresh": fr, "fresh_c": fc, "src": e["source_name"] or "", "url": archive.safe_url(e["source_url"]),
                    "link": link, "brand": brand, "brand_model": bm, "fab_status": fst,
                    "x": " ".join([text, supplier, e["source_name"] or ""]).lower()})
    return out


def query(items: list[dict], q: dict) -> dict:
    """依網址參數篩選：cat、conf、tag、days（7/30/90/0）、sup、q。回傳 {items, total, counts, args}。"""
    cat = q.get("cat", "") if q.get("cat", "") in CATS else ""
    conf = "".join(c for c in q.get("conf", "").upper() if c in CONF_LABEL)
    tag = q.get("tag", "") if q.get("tag", "") in TAGS else ""
    try:
        days = int(q.get("days", "30"))
    except ValueError:
        days = 30
    days = days if days in DAYS else 30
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
