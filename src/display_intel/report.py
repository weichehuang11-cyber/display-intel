"""報告層：把未報告的事件整理成 HTML Email 與 Excel 附件。"""

from __future__ import annotations

import json
import logging
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from jinja2 import Environment, FileSystemLoader, select_autoescape
from openpyxl import Workbook
from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from . import analytics, derive, health, ihv
from .db import DB
from .xlsx_safe import excel_safe, safe_href
from .panel_decode import canonical_maker
from .schema import Confidence, PanelRecord, PanelSpec
from .zh import display_title, to_zh_tw

log = logging.getLogger(__name__)
WOW_MIN_N = 20  # DI-107：與上期比較時，任一邊少於 20 款不畫箭頭（樣本太少，變化只是雜訊）

TEMPLATES = Path(__file__).parent / "templates"

FIELD_LABELS = {
    "brand": "品牌", "model": "機型", "panel_maker": "面板廠", "panel_model": "面板型號", "panel_tech": "面板技術",
    "size_inch": "尺寸", "res_w": "水平解析度", "res_h": "垂直解析度", "surface": "表面處理",
    "sdr_nits": "SDR 亮度", "hdr_peak_nits": "HDR 峰值亮度", "contrast": "對比", "srgb_pct": "sRGB",
    "dci_p3_pct": "DCI-P3", "adobe_rgb_pct": "Adobe RGB", "color_depth_bit": "色深", "delta_e": "ΔE",
    "hdr_formats": "HDR 格式", "certifications": "認證", "refresh_hz": "刷新率", "vrr_range": "VRR 範圍",
    "response_ms": "反應時間", "vrr_tech": "VRR 技術", "backlight": "背光", "mini_led_zones": "Mini LED 分區",
    "dimming": "調光", "pwm_hz": "PWM 頻率", "low_power_tech": "節能技術", "eye_care": "護眼",
    "ntsc_pct": "NTSC", "reflectance_pct": "反射率 %", "haze_pct": "霧度 %", "uniformity_pct": "亮度均勻度 %",
    "viewing_angle": "可視角", "backplane": "背板", "color_depth_desc": "色深（原文）", "touch_structure": "觸控結構",
    "bezel": "邊框", "panel_thickness_mm": "面板厚度 mm", "camera_cutout": "鏡頭位置", "edp_version": "eDP 版本",
    "vrr_min_hz": "VRR 最低 Hz", "panel_power_w": "面板功耗 W", "touch": "觸控", "stylus": "觸控筆", "glass": "玻璃", "screen_to_body_pct": "屏佔比", "form_factor": "形態",
    "cpu_platform": "處理器", "gpu": "顯示卡", "gpu_switching": "顯示切換", "platform_certifications": "平台認證",
    "display_power_tech": "平台顯示節能", "launch_period": "上市時間", "price": "起價", "price_currency": "幣別",
}


def price_text(s) -> str:
    """起價顯示：原幣別，非美元另附約當美元。"""
    if not s.price:
        return ""
    sym = {"USD": "US$", "TWD": "NT$", "CNY": "¥", "EUR": "€", "JPY": "¥", "GBP": "£", "HKD": "HK$"}.get(s.price_currency or "", "")
    txt = f"{sym or (s.price_currency or '') + ' '}{s.price:,.0f}"
    if s.price_currency == "JPY":
        txt += "（日圓）"
    usd = analytics.price_usd(s.price, s.price_currency, analytics.PRICE_CFG["fx"])
    if usd and s.price_currency != "USD":
        txt += f"（約 US${usd:,.0f}）"
    return txt + " 起"
# ---------- 欄位出處 ----------
PROV_SKIP = {"brand", "model", "product_type", "regions", "evidence", "res_h"}
# 比較表欄位 → 規格欄位（用來標示出處記號）
CMP_FIELDS = {"size": "size_inch", "tech": "panel_tech", "res": "res_w", "refresh": "refresh_hz", "response": "response_ms",
              "sdr": "sdr_nits", "hdr": "hdr_peak_nits", "p3": "dci_p3_pct", "surface": "surface", "maker": "panel_maker",
              "touch": "touch", "srgb": "srgb_pct", "adobe": "adobe_rgb_pct", "ntsc": "ntsc_pct"}


def source_mark(fs) -> str:
    """比較表上的小記號：只標「非一般來源」，避免表格太擠。"""
    if fs.kind == "manual":
        return "✎"
    if fs.kind == "panel_datasheet":
        return "面"
    if fs.conf.rank <= Confidence.D.rank:
        return "傳"
    return ""


def provenance(rec: PanelRecord) -> list[dict]:
    """依來源分組列出每個網站提供了哪些欄位（可信度高的在前）。"""
    groups: dict[str, dict] = {}
    for f, v in rec.spec.model_dump().items():
        if f in PROV_SKIP or v in (None, [], ""):
            continue
        fs = rec.source_of(f)
        g = groups.setdefault(fs.label, {"label": fs.label, "url": fs.url, "rank": fs.conf.rank + (9 if fs.kind == "manual" else 0),
                                                   "fields": []})
        g["fields"].append(FIELD_LABELS.get(f, f).replace("水平解析度", "解析度"))
    out = sorted(groups.values(), key=lambda g: -g["rank"])
    for g in out:
        g["fields"] = "、".join(g["fields"])
    return out


# ---------- 季度趨勢圖（100% 堆疊橫條，用表格畫，Email 也能顯示）----------
# 類別色固定順序（已驗證色盲可辨識）；顏色跟著類別走，不跟排名
SERIES_COLORS = ["#2a78d6", "#eb6834", "#1baf7a", "#eda100", "#e87ba4", "#008300", "#6250d6", "#e34948"]
OTHER_COLOR = "#c9c8c2"
_DARK_INK = {"#1baf7a", "#eda100", "#e87ba4", OTHER_COLOR}  # 淺色底用深色字


def backfill_keys(db) -> set:
    """被回溯搜尋（各季新機發表新聞）找到過的紀錄：季度趨勢只用這些與寫明上市季度的機型，口徑一致。"""
    keys = set()
    for (payload,) in db.conn.execute("SELECT payload FROM events WHERE category = 'panel' AND payload LIKE '%\"tag\": \"backfill\"%'"):
        try:
            keys.add(json.loads(payload)["record"]["key"])
        except (KeyError, ValueError, TypeError):
            continue
    return keys


def trend_bars(qt: dict) -> dict:
    """幫每個趨勢項目加上橫條分段（segments）與圖例（legend）。"""
    for d in qt.get("dims", []):
        colors = {b: SERIES_COLORS[i] for i, b in enumerate(d["buckets"][:len(SERIES_COLORS)])}
        d["legend"] = [{"name": b, "color": c} for b, c in colors.items()]
        has_other = False
        for row in d["rows"]:
            segs, total = [], 0.0
            for b, c in colors.items():
                share = row["share"].get(b) or 0
                if share > 0:
                    pct = round(share * 100, 1)
                    total += pct
                    segs.append({"name": b, "pct": pct, "color": c, "ink": "#0b0b0b" if c in _DARK_INK else "#ffffff"})
            if row["n"] and total < 99.5:
                has_other = True
                segs.append({"name": "其他", "pct": round(100 - total, 1), "color": OTHER_COLOR, "ink": "#0b0b0b"})
            row["segments"] = segs
        if has_other:
            d["legend"].append({"name": "其他", "color": OTHER_COLOR})
    return qt


VENDOR_ORDER = ["Intel", "NVIDIA", "AMD", "Qualcomm"]
FAB_STATUS = {"planned": "規劃", "construction": "建廠", "equipment": "設備進駐", "trial": "試產",
              "mass_production": "量產", "shutdown": "停產", "other": "動態"}
PLATFORM_CATEGORY = {"sync": "同步技術", "power": "節能技術", "image": "畫質技術", "interface": "介面標準",
                     "certification": "平台認證", "other": "其他"}


def _fmt(v) -> str:
    if v is None or v == []:
        return ""
    if isinstance(v, bool):
        return "是" if v else "否"
    if isinstance(v, float):
        return f"{v:g}"
    if isinstance(v, list):
        return "、".join(map(str, v))
    return str(v)


# DI-115（12-29）：Excel 規格欄的單位，表頭寫成「SDR 亮度（nits）」，和「人工更正」頁「刷新率（Hz）」同一種寫法
FIELD_UNITS = {"size_inch": "吋", "res_w": "px", "res_h": "px", "sdr_nits": "nits", "hdr_peak_nits": "nits",
               "srgb_pct": "%", "dci_p3_pct": "%", "adobe_rgb_pct": "%", "ntsc_pct": "%", "color_depth_bit": "bit",
               "refresh_hz": "Hz", "response_ms": "ms", "pwm_hz": "Hz", "mini_led_zones": "區", "screen_to_body_pct": "%"}


def xl_head(f: str) -> str:
    label = FIELD_LABELS.get(f, f)
    u = FIELD_UNITS.get(f)
    return f"{label}（{u}）" if u and u not in label else label


def _xl(v):
    """DI-115：寫進 Excel 的值。數字照數字寫（篩選「大於 600」、由大到小排序才對），其他和 _fmt 一樣轉成文字。
    _fmt 只給信和網頁用。"""
    if v is None or v == [] or v == "":
        return None
    if isinstance(v, bool):
        return "是" if v else "否"
    if isinstance(v, (int, float)):
        return v
    if isinstance(v, list):
        return "、".join(map(str, v))
    return str(v)


def _current_record(db: DB, ev: dict) -> PanelRecord:
    """事件裡存的是當時的快照；報告改用資料庫中最新、已合併的紀錄。"""
    snap = ev["payload"]["record"]
    rec = db.get_panel(snap["key"])
    if rec is None:
        from .verify import find_existing
        rec = find_existing(db, PanelSpec(**snap["spec"]))
    return rec or PanelRecord.model_validate(snap)


def article_title(db: DB, url: str | None) -> str | None:
    if not url:
        return None
    row = db.conn.execute("SELECT title FROM articles WHERE url = ?", (url,)).fetchone()
    return row[0] if row else None


def mark_not_new(db: DB, grouped: dict[str, dict], today) -> list[dict]:
    """DI-016：建立紀錄的文章看不出是新發表（零件頁、整新、零售頁、社群、促銷／選購文、舊處理器等）的「新機」
    不列進本期新機，在 g["not_new"] 記原因。每次出報告都重新判斷，所以新舊資料一樣適用。回傳被排除的清單（給 log）。"""
    from .derive import not_new_reason
    out = []
    for g in grouped.values():
        if g["kind"] != "new" or g.get("watch_seed"):
            continue
        rec = g["rec"]
        why = not_new_reason(rec.spec, rec.source_url, article_title(db, rec.source_url), today)
        if why:
            g["not_new"] = why
            out.append({"brand": rec.spec.brand, "model": rec.spec.model, "reason": why, "source_url": rec.source_url})
    if out:
        log.info("不算本期新機：%d 筆（零件頁、整新、零售頁、社群、促銷或舊款）", len(out))
    return out


def panel_card(rec: PanelRecord, changes: dict | None = None, tags: list[str] | None = None) -> dict:
    s = rec.spec
    if s.size_inch and rec.size_corrected:
        size = f'{s.size_inch:g}"（實際 {rec.size_corrected:g}"，推算）'
    elif s.size_inch:
        size = f'{s.size_inch:g}"'
    elif rec.size_inferred:
        size = f'{rec.size_inferred:g}"（推算）'
    else:
        size = ""
    screen = "・".join(x for x in [size, s.panel_tech or "", f"{s.res_w}×{s.res_h}" if s.res_w and s.res_h
                                   else (f"{rec.res_inferred}（由型號推算）" if rec.res_inferred else ""),
                                   f"{s.refresh_hz:g}Hz" if s.refresh_hz else "",
                                   f"反應時間 {s.response_ms:g}ms" if s.response_ms else ""] if x)
    code = derive.surface_code(s.surface)
    surface = (f"{code}（{derive.SURFACE_LABELS.get(code, code)}）" if code in derive.SURFACE_LABELS else code) if code else ""
    if s.surface and not code:
        surface = s.surface  # 認不得的寫法照原文顯示
    bright = "・".join(x for x in [f"SDR {s.sdr_nits:g} nits" if s.sdr_nits else "",
                                   f"HDR {s.hdr_peak_nits:g} nits" if s.hdr_peak_nits else "",
                                   f"對比 {s.contrast}" if s.contrast else ""] if x)
    gamut = "・".join(x for x in [f"DCI-P3 {s.dci_p3_pct:g}%" if s.dci_p3_pct else "",
                                  f"sRGB {s.srgb_pct:g}%" if s.srgb_pct else "",
                                  f"Adobe RGB {s.adobe_rgb_pct:g}%" if s.adobe_rgb_pct else "",
                                  f"NTSC {s.ntsc_pct:g}%" if s.ntsc_pct else "",
                                  f"{s.color_depth_bit}-bit" if s.color_depth_bit else "",
                                  f"ΔE {s.delta_e:g}" if s.delta_e else ""] if x)
    maker = rec.maker
    maker_txt = (f"{maker}（由型號推算）" if rec.panel_maker_inferred else maker) if maker else ""
    panel = " ".join(x for x in [maker_txt, s.panel_model or ""] if x)
    extras = "・".join(x for x in [
        f"品牌命名：{s.display_marketing_name}" if s.display_marketing_name else "",
        _fmt(s.vrr_tech), f"Mini LED {s.mini_led_zones} 區" if s.mini_led_zones else "",
        f"{s.dimming} 調光" if s.dimming else "", f"PWM {s.pwm_hz:g}Hz" if s.pwm_hz else "",
        _fmt(s.low_power_tech), _fmt(s.display_power_tech), _fmt(s.certifications), _fmt(s.hdr_formats)] if x)
    def g(*parts):
        return "・".join(x for x in parts if x)
    optics = g(f"反射率 {s.reflectance_pct:g}%" if s.reflectance_pct else "", f"霧度 {s.haze_pct:g}%" if s.haze_pct else "",
               f"均勻度 {s.uniformity_pct:g}%" if s.uniformity_pct else "", f"可視角 {s.viewing_angle}" if s.viewing_angle else "")
    structure = g(s.backplane or "", s.color_depth_desc or "", f"觸控 {s.touch_structure}" if s.touch_structure else "",
                  f"蓋板 {s.glass}" if s.glass else "")
    mechanics = g(f"邊框 {s.bezel}" if s.bezel else "", f"屏佔比 {s.screen_to_body_pct:g}%" if s.screen_to_body_pct else "",
                  f"面板厚 {s.panel_thickness_mm:g}mm" if s.panel_thickness_mm else "", f"鏡頭 {s.camera_cutout}" if s.camera_cutout else "")
    interface = g(s.edp_version or "", f"VRR 最低 {s.vrr_min_hz:g}Hz" if s.vrr_min_hz else "",
                  f"面板功耗 {s.panel_power_w:g}W" if s.panel_power_w else "")
    if s.touch is True:
        touch = "支援觸控" + (f"・觸控筆 {s.stylus}" if s.stylus else "")
    elif s.touch is False:
        touch = "不支援觸控"
    else:
        touch = f"觸控筆 {s.stylus}" if s.stylus else ""
    derived = "・".join(x for x in [f"{rec.ppi:g} PPI" if rec.ppi else "", rec.aspect_ratio or "",
                                    f"像素密度{rec.density_class}" if rec.density_class else "",
                                    ("面板原廠規格：" + "、".join(FIELD_LABELS.get(f, f) for f in rec.panel_spec_fields))
                                    if rec.panel_spec_fields else ""] if x)
    change_text = "；".join(f"{FIELD_LABELS.get(k, k)}：{_fmt(o) or '—'} → {_fmt(n)}" for k, (o, n) in (changes or {}).items())
    known, total = analytics.completeness(rec)
    return {
        "score": f"{known}/{total}", "score_pct": round(known / total * 100), "missing": "、".join(analytics.missing_fields(rec)),
        "key": rec.key, "rec": rec, "brand": s.brand or "", "model": s.model or "",
        "screen": screen, "bright": bright, "gamut": gamut, "surface": surface, "touch": touch,
        "optics": optics, "structure": structure, "mechanics": mechanics, "interface": interface,
        "platform": ihv.platform_text(s), "ihv": ihv.evaluate(s), "panel": panel or "面板來源待確認", "panel_known": bool(panel),
        "extras": extras, "derived": derived, "tags": tags or [], "provenance": provenance(rec), "price": price_text(s),
        "confidence": rec.confidence.label, "conf_code": rec.confidence.value,
        "source_name": rec.source_name, "source_url": rec.source_url, "changes": change_text,
        "changes_list": change_rows(rec, changes),
        "spec": s.model_dump(), "record": rec.model_dump(mode="json"),
        # 舊欄位（AI 摘要與 Excel 使用）
        "size": size, "tech": s.panel_tech or "", "res": f"{s.res_w}×{s.res_h}" if s.res_w and s.res_h else "",
        "refresh": f"{s.refresh_hz:g}Hz" if s.refresh_hz else "", "panel_src": panel or "待確認",
    }


def group_by_model(cards: list[dict]) -> list[dict]:
    """同一款機型的不同螢幕選配合併成一張卡片（例如 OMEN 15 的 FHD 144Hz 與 QHD 165Hz）。"""
    from .verify import _norm, model_norm
    groups: dict[tuple, list[dict]] = {}
    for c in cards:
        k = (_norm(c["rec"].spec.brand), model_norm(c["rec"].spec))
        groups.setdefault(k, []).append(c)
    out = []
    for opts in groups.values():
        opts.sort(key=lambda c: (-c["rec"].confidence.rank, -c["score_pct"]))
        best = max(opts, key=lambda c: c["score_pct"])
        head = dict(opts[0])
        head["options"] = opts
        head["tags"] = list(dict.fromkeys(t for c in opts for t in c["tags"]))
        head["score"], head["score_pct"] = best["score"], best["score_pct"]
        head["panel_known"] = any(c["panel_known"] for c in opts)
        head["sources"] = list({c["source_url"]: c for c in opts if c["source_url"]}.values())[:3]
        out.append(head)
    return sorted(out, key=lambda c: (c["brand"].lower(), c["model"].lower()))


def watch_rows(db: DB, cfg: dict, records: list[PanelRecord], updated_keys: set[str]) -> list[dict]:
    """關注機型總覽：每個關注項目一列。"""
    from .enrich import watch_items, watch_matches
    rows = []
    for item in watch_items(cfg):
        recs = [r for r in records if watch_matches(item, r.spec) and r.confidence.rank >= Confidence.C.rank]
        if not recs:
            checked = db.watch_last_checked(item["name"])
            rows.append({"name": item["name"], "models": "", "screen": "", "score": "—", "score_pct": 0, "updated": False,
                         "status": "查無規格頁，下次回查再試" if checked else "排隊建檔中"})
            continue
        # 同一系列有好幾代時，先比世代（Gen 數字、年份），再比資料完整度：比較表顯示最新一代
        best = max(recs, key=lambda r: (_generation(r.spec.model), analytics.completeness(r)[0]))
        k, t = analytics.completeness(best)
        models = list(dict.fromkeys(r.spec.model for r in recs if r.spec.model))
        card = panel_card(best)
        rows.append({"name": item["name"], "models": "、".join(models[:4]) + (f" 等 {len(models)} 款" if len(models) > 4 else ""),
                     "screen": card["screen"], "score": f"{k}/{t}", "score_pct": round(k / t * 100),
                     "updated": any(r.key in updated_keys for r in recs), "status": "",
                     "options": len(recs), "source_url": best.source_url})
    return rows


def backfill_status(db: DB, cfg: dict, added: int) -> dict | None:
    from . import backfill
    if not (cfg.get("backfill") or {}).get("enabled"):
        return None
    p = backfill.progress(db, cfg)
    return {"added": added, "quarters": p["quarters"], "done": p["done"], "total": p["total"],
            "start_on": cfg["backfill"].get("start_on")}


def report_boundaries(db: DB, before: datetime) -> list[datetime]:
    """之前每一次真的寄出週報的時間（runs 表 report 紀錄，有主旨的才算；dry-run 不寫）。由舊到新、只取 before 之前的。"""
    from datetime import timezone
    b = before if before.tzinfo else before.replace(tzinfo=timezone.utc)
    out = []
    try:
        rows = db.conn.execute("SELECT finished, stats FROM runs WHERE stage = 'report' ORDER BY id").fetchall()
    except Exception:
        return out
    for fin, stats in rows:
        if not fin or '"subject"' not in (stats or ""):
            continue
        try:
            t = datetime.fromisoformat(fin)
        except ValueError:
            continue
        t = t if t.tzinfo else t.replace(tzinfo=timezone.utc)
        if t < b:
            out.append(t)
    return sorted(out)


def report_periods(db: DB, today: datetime, days: int) -> tuple[datetime, datetime]:
    """DI-089（12-29）：本期＝上次寄出之後；上一期＝再上一次到上一次。以前用「今天往前 7 天的 0 點」，
    會把上一期週日完整蒐集（上一期已經報過）又算進本期。還沒寄過的時候照舊。回傳（本期起點, 上一期起點）。"""
    bounds = report_boundaries(db, today)
    fallback = (today - timedelta(days=days)).replace(hour=0, minute=0, second=0, microsecond=0)
    if not bounds:
        return fallback, fallback - timedelta(days=days)
    start = bounds[-1]
    if not today.tzinfo:
        start = start.replace(tzinfo=None)
    prev = bounds[-2] if len(bounds) > 1 else start - timedelta(days=days)
    if not today.tzinfo:
        prev = prev.replace(tzinfo=None)
    return start, prev


def ctx_label(weekly: bool) -> str:
    return "本週" if weekly else "今日"


def _issue_day(cfg: dict, today: datetime):
    from .config import slot_date
    return slot_date(cfg, today) if today.tzinfo else today.date()


def group_panel_events(db: DB, events: list[dict], today) -> tuple[dict, list[dict], int]:
    """同一款機型在一期裡可能有多個事件（新增後又補規格），合併成一張卡片。回溯、待確認（E）拿掉。
    回傳（合併後, 不算新機的清單, 回溯筆數）。本期與上一期（DI-107）共用，規則才會一樣。"""
    priority = {"rumor_confirmed": 3, "new": 2, "updated": 1}
    grouped: dict[str, dict] = {}
    for e in (e for e in events if e["category"] == "panel"):
        rec = _current_record(db, e)
        g = grouped.setdefault(rec.key, {"rec": rec, "kind": e["kind"], "changes": {}, "watch_seed": False, "backfill": False})
        if priority.get(e["kind"], 0) > priority.get(g["kind"], 0):
            g["kind"] = e["kind"]
        if e["payload"].get("tag") == "backfill":
            g["backfill"] = True  # 回溯的歷史資料：只進季度趨勢與 Excel，不出現在本期卡片
        if e["kind"] == "new" and e["payload"].get("tag") == "watch":
            g["watch_seed"] = True  # 關注清單主動建檔的既有機型，不算本期新機
        g["changes"].update(e["payload"].get("changes") or {})
    not_new = mark_not_new(db, grouped, today)
    backfilled = sum(1 for g in grouped.values() if g["backfill"])
    grouped = {k: g for k, g in grouped.items() if not g["backfill"]}
    grouped = {k: g for k, g in grouped.items() if g["rec"].confidence != Confidence.E}  # 待確認（例如不是筆電）不列入
    return grouped, not_new, backfilled


def period_new_records(grouped: dict) -> list[PanelRecord]:
    """本期新機（信頭「新機型」卡片那批）：排除關注建檔、看不出是新發表的、傳聞。"""
    return [g["rec"] for g in grouped.values()
            if g["kind"] == "new" and not g["watch_seed"] and not g.get("not_new") and g["rec"].confidence != Confidence.D]


def reported_events(db: DB, after: datetime, upto: datetime) -> list[dict]:
    """DI-107：在 (after, upto] 之間寄出過的事件（上一期）。寄出時間存在 events.reported_at（UTC）。"""
    from datetime import timezone
    a = after if after.tzinfo else after.replace(tzinfo=timezone.utc)
    b = upto if upto.tzinfo else upto.replace(tzinfo=timezone.utc)
    lo = (a - timedelta(days=1)).astimezone(timezone.utc).isoformat()
    rows = db.conn.execute("SELECT * FROM events WHERE reported_at IS NOT NULL AND reported_at >= ? ORDER BY id", (lo,)).fetchall()
    out = []
    for r in rows:
        try:
            t = datetime.fromisoformat(r["reported_at"])
        except (TypeError, ValueError):
            continue
        t = t if t.tzinfo else t.replace(tzinfo=timezone.utc)
        if a < t <= b + timedelta(minutes=30):  # 寄出後才寫 runs.finished，事件的 reported_at 會早一點；留 30 分鐘緩衝
            out.append(dict(r) | {"payload": json.loads(r["payload"])})
    return out


def _sent_new_records(db: DB, after: datetime, upto: datetime) -> list[PanelRecord] | None:
    """DI-107：(after, upto] 寄出過的新機，用和本期相同的規則重算。讀不到就回 None（照舊用 first_seen）。"""
    try:
        return period_new_records(group_panel_events(db, reported_events(db, after, upto), upto)[0])
    except Exception as exc:  # 舊事件格式讀不到時不影響寄信
        log.warning("上一期新機重算失敗，週對週改用舊算法：%s", exc)
        return None


def build_context(events: list[dict], db: DB, cfg: dict, today: datetime) -> dict:
    weekly = (cfg.get("schedule") or {}).get("cadence", "daily") == "weekly"
    analytics.configure_price(cfg)
    period_start, prev_start = report_periods(db, today, 7 if weekly else 1)

    grouped, not_new, backfilled = group_panel_events(db, events, today)
    all_records = db.all_panels()
    period_new = [{"rec": r} for r in period_new_records(grouped)]
    # DI-107（12-29）：週對週、技術提及率的「本期」就是信頭那批新機（同一套排除規則）；
    # 「上一期」是上一次寄出的那批，用同一套規則重算。從沒寄過時照舊用 first_seen 篩。
    cur_new = [x["rec"] for x in period_new]
    has_sent = bool(report_boundaries(db, today))
    prev_new = _sent_new_records(db, prev_start, period_start) if has_sent else None
    base_new = _sent_new_records(db, period_start - timedelta(days=30), period_start) if has_sent else None
    standout_lines, tags = analytics.standouts(period_new, all_records, period_start)

    def card(g):
        return panel_card(g["rec"], g["changes"] if g["kind"] != "new" else None, tags.get(g["rec"].key))

    by_name = lambda c: (c["brand"].lower(), c["model"].lower())
    is_rumor = lambda g: g["rec"].confidence == Confidence.D
    new_panels = sorted((card(g) for g in grouped.values()
                         if g["kind"] == "new" and not g["watch_seed"] and not g.get("not_new") and not is_rumor(g)), key=by_name)
    updates = sorted((card(g) for g in grouped.values() if g["kind"] == "updated" and not is_rumor(g)), key=by_name)
    confirmed = sorted((card(g) for g in grouped.values() if g["kind"] == "rumor_confirmed"), key=by_name)
    rumor_panels = sorted((card(g) for g in grouped.values() if is_rumor(g)), key=by_name)
    ev_rumor = lambda e: e.get("confidence") == "D"

    platform = [e for e in events if e["category"] == "platform"]
    platform_rows = sorted(
        [{"vendor": e["payload"]["vendor"], "tech": e["payload"]["tech_name"],
          "category": PLATFORM_CATEGORY.get(e["payload"]["category"], ""),
          "summary": to_zh_tw(e["payload"]["summary"]), "affected": "、".join(FIELD_LABELS.get(x, x) for x in e["payload"].get("affected_specs", [])),
          "confidence": Confidence(e["confidence"]).label if e.get("confidence") else "",
          "conf_code": e.get("confidence") or "C",
          "source_name": e["source_name"], "source_url": e["source_url"], "rumor": ev_rumor(e) or e["kind"] == "rumor"}
         for e in platform],
        key=lambda r: VENDOR_ORDER.index(r["vendor"]) if r["vendor"] in VENDOR_ORDER else 99)
    fab_rows = []
    for e in events:
        if e["category"] != "fab":
            continue
        fp, fst, _ = derive.clean_fab(e["payload"], e["kind"], e.get("created_at"))  # DI-022：舊事件出報告時也套用
        fab_rows.append({"maker": canonical_maker(fp["maker"]), "site": fp.get("fab_site") or "",
                         "gen": fp.get("generation") or "", "tech": fp.get("technology") or "",
                         "status": FAB_STATUS.get(fst, fst), "milestone": fp.get("milestone") or "",
                         "capacity": fp.get("capacity_sheets_per_month"),
                         "summary": to_zh_tw(fp["summary"]), "confidence": Confidence(e["confidence"]).label if e.get("confidence") else "",
                         "source_name": e["source_name"], "source_url": e["source_url"], "rumor": ev_rumor(e)})
    industry = []
    for e in events:
        if e["category"] != "industry":
            continue
        shown, orig = display_title(e["payload"].get("title") or "", e["payload"].get("title_zh"))
        industry.append({"title": shown, "title_orig": orig, "note": to_zh_tw(e["payload"]["note"]),
                         "source_name": e["source_name"], "source_url": e["source_url"]})

    ctx = {
        # DI-082：主旨和報告日期用排程那天（延遲到週一凌晨寄出仍寫週日）
        "date": _issue_day(cfg, today).strftime("%Y-%m-%d"), "weekday": "一二三四五六日"[_issue_day(cfg, today).weekday()],
        "new_panels": new_panels, "updates": updates, "confirmed": confirmed, "not_new": not_new,
        "rumor_panels": rumor_panels,
        "platform": [r for r in platform_rows if not r["rumor"]],
        "platform_rumors": [r for r in platform_rows if r["rumor"]],
        "fabs": [r for r in fab_rows if not r["rumor"]], "fab_rumors": [r for r in fab_rows if r["rumor"]],
        "industry": industry,
        "kpis": analytics.kpis(new_panels),
        "new_options": len(new_panels),
        "standouts": standout_lines,
        "wow": analytics.week_over_week(all_records, period_start, 7 if weekly else 1, prev_start=prev_start,
                                        cur=cur_new, prev=prev_new, min_n=WOW_MIN_N),
        "mentions": analytics.tech_mentions(all_records, period_start, cur=cur_new, base=base_new),
        "matrix": analytics.brand_maker_matrix(all_records),
        "rumor_tracker": analytics.rumor_tracker(all_records, today),
        "to_fill": analytics.to_fill(all_records, today),
        "platform_matrix": ihv.platform_matrix(all_records, today),
        "quarterly": trend_bars(analytics.quarterly_trends(all_records, eligible_keys=backfill_keys(db))),
        **_cross_ctx(all_records),
        "price_matrix": analytics.price_spec_matrix(all_records),
        "backfill": backfill_status(db, cfg, backfilled),
        "watch": watch_rows(db, cfg, all_records, set(grouped)),
        "watch_cmp": watch_comparison(db, cfg, all_records, set(grouped)) if cfg.get("watchlist") else None,
    }
    # 卡片依機型合併（螢幕選配列在同一張卡片內）
    for k in ("new_panels", "updates", "confirmed", "rumor_panels"):
        ctx[k + "_flat"] = ctx[k]
        ctx[k] = group_by_model(ctx[k])
    ctx["panel_known"] = sum(1 for c in ctx["new_panels"] if c["panel_known"])
    ctx["compare_new"] = comparison(ctx["new_panels"])
    ctx["spec_cols"] = [{"key": k, "head": h, "unit": u, "width": w} for k, h, u, w in DESKTOP_COLS]
    ctx["mobile_grid"] = [[{"key": k, "head": h, "unit": u} for k, h, u in row] for row in MOBILE_GRID]
    # 詳細規格附錄：有亮點、資料多的排前面（手機版只顯示前 mobile_cards 款）
    ctx["appendix"] = sorted(ctx["new_panels"], key=lambda c: (not c.get("tags"), -c["score_pct"], c["brand"].lower()))
    ctx["mobile_cards"] = (cfg.get("report") or {}).get("mobile_cards", 8)
    # DI-106（12-29）：信只留這期要看的（Gmail 超過約 102 KB 會截斷），其他收在附件 Excel 與網頁版，信裡每段寫在哪一頁
    rcfg = cfg.get("report") or {}
    ctx["mail_cards"] = rcfg.get("mail_cards", ctx["mobile_cards"])           # 新機詳細規格卡片
    ctx["mail_max_updates"] = rcfg.get("mail_max_updates", 15)                 # 規格更新列幾款
    pick_n = rcfg.get("mail_max_models", 12)                                   # 新機比較表列幾款
    pick = {o["rec"].key for c in ctx["appendix"][:pick_n] for o in (c.get("options") or [c])}
    ctx["compare_mail"] = []
    for seg in ctx["compare_new"]:
        rows, keep = [], False
        for r in seg["rows"]:
            if r["label"]:
                keep = r["rec"].key in pick
            if keep:
                rows.append(r)
        if rows:
            ctx["compare_mail"].append({"name": seg["name"], "rows": rows, "shown": sum(1 for r in rows if r["label"]),
                                        "total": sum(1 for r in seg["rows"] if r["label"])})
    ctx["compare_mail_n"] = sum(x["shown"] for x in ctx["compare_mail"])
    ctx["mail_grid"] = [[{"key": k, "head": h, "unit": u, "span": n} for k, h, u, n in row] for row in MAIL_GRID]
    if ctx["kpis"]:
        ctx["kpis"][0] = {"label": "新機型", "value": str(len(ctx["new_panels"])),
                          "note": f"共 {len(new_panels)} 種螢幕選配"}
        if ctx["new_panels"]:  # 完整度以每款機型資料最完整的選配計算，與卡片一致
            avg = sum(c["score_pct"] for c in ctx["new_panels"]) / len(ctx["new_panels"])
            for k in ctx["kpis"]:
                if k["label"] == "平均規格完整度":
                    k.update({"label": f"{ctx_label(weekly)}新機完整度", "value": f"{avg:.0f}%", "note": "剛發表，評測多半還沒出"})
        mature, n_mature = analytics.mature_completeness(all_records, today)
        ctx["kpis"].append({"label": "上市滿 30 天完整度", "value": f"{mature:.0%}" if mature is not None else "—",
                            "note": f"{n_mature} 款｜目標 75%" if mature is not None else "資料累積中｜目標 75%"})
    ctx["ongoing"] = ongoing(db, cfg, ctx)
    ctx["weekly"] = weekly
    ctx["title"] = "筆電顯示器情報週報" if weekly else "筆電顯示器情報日報"
    ctx["period_label"] = "本週" if weekly else "今日"
    ctx["prev_label"] = "上週" if weekly else "昨日"
    if weekly and has_sent:  # DI-107：寫真正的起點（上次寄出之後），不是固定往前 7 天
        st = period_start.astimezone(today.tzinfo) if today.tzinfo and period_start.tzinfo else period_start
        ctx["period"] = f"資料期間：{st.strftime('%m/%d %H:%M')}（上次寄出）之後到 {today.strftime('%m/%d')}"
    elif weekly:
        ctx["period"] = f"資料期間：{(today - timedelta(days=6)).strftime('%m/%d')}–{today.strftime('%m/%d')}（過去 7 天）"
    else:
        ctx["period"] = "資料期間：前一日報告後至今"
    ctx["trend"] = weekly_trend(db) if (weekly or today.weekday() == 0) else None
    n_rumor = len(rumor_panels) + len(ctx["platform_rumors"]) + len(ctx["fab_rumors"])
    ctx["subject"] = (f"{cfg['report'].get('subject_prefix', '[顯示器情報]')} {ctx['date']}｜"
                      f"新機 {len(ctx['new_panels'])}・更新 {len(ctx['updates'])}・平台 {len(ctx['platform'])}・"
                      f"產線 {len(ctx['fabs'])}・傳聞 {n_rumor}")
    try:
        ctx["health"] = health.build(db, cfg, today, all_records, 7 if weekly else 1)
    except Exception as exc:  # 健康檢查失敗不影響寄報告
        log.warning("健康檢查失敗：%s", exc)
        ctx["health"] = None
    return ctx


def ongoing(db: DB, cfg: dict, ctx: dict) -> list[dict]:
    """今天沒有新消息的類別，列出近期仍在討論的主題。"""
    days = cfg["report"].get("ongoing_days", 30)
    recent = [e for e in db.recent_events(days) if e.get("reported_at")]
    out = []
    checks = [("新機型與面板", "panel", not ctx["new_panels"]),
              ("平台技術", "platform", not ctx["platform"]),
              ("面板廠產線", "fab", not ctx["fabs"])]
    for label, cat, empty in checks:
        if not empty:
            continue
        items = []
        for e in [e for e in recent if e["category"] == cat][:4]:
            p = e["payload"]
            if cat == "panel":
                s = p["record"]["spec"]
                title = f"{s.get('brand') or ''} {s.get('model') or ''} {s.get('panel_tech') or ''}".strip()
            elif cat == "platform":
                title = f"{p['vendor']} {p['tech_name']}：{p['summary']}"
            else:
                title = f"{p['maker']} {p.get('generation') or ''} {p.get('technology') or ''}：{p['summary']}"
            items.append({"title": title, "date": e["created_at"][:10], "source_url": e["source_url"]})
        out.append({"label": label, "entries": items})
    return out


def weekly_trend(db: DB) -> dict | None:
    """每週一：近 30 天新增紀錄的面板技術、刷新率分布。"""
    from datetime import timedelta, timezone
    since = datetime.now(timezone.utc) - timedelta(days=30)
    recs = [r for r in db.all_panels() if r.first_seen >= since and r.confidence.rank >= Confidence.C.rank]
    if len(recs) < 5:
        return None
    tech = Counter("OLED" if r.spec.panel_tech and "oled" in r.spec.panel_tech.lower() else
                   ("LCD" if r.spec.panel_tech else "未知") for r in recs)
    refresh = Counter(f"{r.spec.refresh_hz:g}Hz" for r in recs if r.spec.refresh_hz)
    makers = Counter(r.maker for r in recs if r.maker)
    return {"count": len(recs), "tech": tech.most_common(), "refresh": refresh.most_common(5),
            "makers": makers.most_common(5)}


def highlights(ctx: dict, llm=None) -> list[str]:
    """重點摘要：有 AI 就請 AI 寫，失敗就用規則產生。"""
    facts = {
        "新機": [f"{r['brand']} {r['model']} {r['size']} {r['tech']} {r['res']} {r['refresh']} {r['panel_src']}" for r in ctx["new_panels"][:15]],
        "規格更新": [f"{r['brand']} {r['model']}：{r['changes']}" for r in ctx["updates"][:10]],
        "傳聞證實": [f"{r['brand']} {r['model']}" for r in ctx["confirmed"]],
        "平台": [f"{r['vendor']} {r['tech']}：{r['summary']}" for r in ctx["platform"][:10]],
        "產線": [f"{r['maker']} {r['gen']} {r['status']}：{r['summary']}" for r in ctx["fabs"][:10]],
        "傳聞": [f"{r['brand']} {r['model']} {r['tech']} {r['refresh']}" for r in ctx["rumor_panels"][:10]],
        "關鍵數字": [f"{k['label']}：{k['value']}（{k['note']}）" for k in ctx.get("kpis", [])],
        "亮點": ctx.get("standouts", []),
        "與上期比較": [f"{w['metric']}：{w['prev']} → {w['now']}" for w in (ctx.get("wow") or [])],
    }
    if llm is not None and any(facts.values()):
        try:
            data = llm.complete_json(
                f"你是筆電顯示器市場分析師。根據提供的{ctx.get('period_label', '今日')}資料，用繁體中文寫 3 到 5 句重點，最重要的放第一句。"
                "只能使用提供的資料，不可加入資料以外的資訊。傳聞必須註明是傳聞。"
                "最後一句寫一個值得關注的市場或技術觀察（例如哪類規格變多、哪家面板廠出現較多），但仍只能根據資料。"
                '只輸出 JSON：{"highlights": ["...", "..."]}',
                json.dumps(facts, ensure_ascii=False))
            hl = [h for h in data.get("highlights", []) if isinstance(h, str) and h.strip()]
            if hl:
                return hl[:5]
        except Exception as exc:
            log.warning("AI 重點摘要失敗，改用規則摘要：%s", exc)
    out = []
    if ctx["new_panels"]:
        techs = Counter(r["tech"] or "未標示" for r in ctx["new_panels"])
        out.append(f"新增 {len(ctx['new_panels'])} 款機型面板紀錄，面板技術分布："
                   + "、".join(f"{k} {v} 款" for k, v in techs.most_common()) + "。")
    if ctx["updates"]:
        out.append(f"{len(ctx['updates'])} 款既有機型補上或修正規格。")
    if ctx["confirmed"]:
        out.append(f"{len(ctx['confirmed'])} 則先前傳聞獲得證實。")
    if ctx["platform"]:
        out.append(f"平台廠動態 {len(ctx['platform'])} 則：" + "、".join(sorted({r['vendor'] for r in ctx['platform']})) + "。")
    if ctx["fabs"]:
        out.append(f"面板廠產線動態 {len(ctx['fabs'])} 則。")
    return out or [f"{ctx.get('period_label', '今日')}沒有新的官方或媒體消息，下方列出近期仍在討論的主題。"]


def render_html(ctx: dict) -> str:
    env = Environment(loader=FileSystemLoader(TEMPLATES), autoescape=select_autoescape(["html", "j2"]))
    env.filters["href"] = safe_href  # DI-100：出處連結只收 http、https
    return env.get_template("report.html.j2").render(**ctx)


CHANGE_EXTRA_LABELS = {"display_marketing_name": "螢幕行銷名稱", "product_type": "產品類型", "regions": "地區"}


def _cross_ctx(all_records) -> dict:
    """交叉分析（全部分類兩兩交叉＋關聯總覽）與綜合比較（每個分類值的規格輪廓）。"""
    ms = analytics.cross_models(all_records)
    tables = analytics.cross_tables(ms)
    return {"cross": tables, "assoc": analytics.association_matrix(tables), "profile": analytics.profile_table(ms),
            "medians": analytics.median_table(ms), "cross_n": len(ms)}


def change_rows(rec: PanelRecord, changes: dict | None) -> list[tuple]:
    """規格更新的逐欄明細（欄位, 原本, 現在, 新出處）。解析度寬高合成一列、價格與幣別合成一列。"""
    ch = dict(changes or {})
    rows = []
    if "res_w" in ch or "res_h" in ch:
        (ow, nw), (oh, nh) = ch.pop("res_w", (rec.spec.res_w, rec.spec.res_w)), ch.pop("res_h", (rec.spec.res_h, rec.spec.res_h))
        res = lambda w, h: f"{_fmt(w)}×{_fmt(h)}" if w and h else ""
        rows.append(("解析度", res(ow, oh), res(nw, nh), rec.source_of("res_w").label.split("・")[0]))
    if "price" in ch or "price_currency" in ch:
        (op, np_), (oc, nc) = ch.pop("price", (rec.spec.price, rec.spec.price)), ch.pop("price_currency", (rec.spec.price_currency, rec.spec.price_currency))
        pr = lambda p, c: f"{_fmt(p)} {c or ''}".strip() if p else ""
        rows.append(("起價", pr(op, oc), pr(np_, nc), rec.source_of("price").label.split("・")[0]))
    for k, (o, n) in ch.items():
        label = FIELD_LABELS.get(k) or CHANGE_EXTRA_LABELS.get(k, k)
        rows.append((label, _fmt(o) or "", _fmt(n) or "", rec.source_of(k).label.split("・")[0]))
    return rows


def current_values(rec: PanelRecord) -> dict:
    """人工更正範本的提示：每個欄位目前的數值與出處（顯示在儲存格註解，不會被當成更正）。"""
    from .corrections import SHEET_COLUMNS
    out = {}
    for _, f in SHEET_COLUMNS:
        if f == "res":
            v = f"{rec.spec.res_w}x{rec.spec.res_h}" if rec.spec.res_w and rec.spec.res_h else None
            src = rec.source_of("res_w")
        elif hasattr(rec.spec, f):
            v, src = getattr(rec.spec, f), rec.source_of(f)
        else:
            continue
        if v not in (None, "", []):
            out[f] = f"目前：{_fmt(v) if not isinstance(v, bool) else ('是' if v else '否')}\n出處：{src.label}"
    return out


def write_excel(ctx: dict, db: DB, path: Path) -> Path:
    wb = Workbook()
    head_font, head_fill = Font(bold=True, color="FFFFFF"), PatternFill("solid", fgColor="1F4E79")
    fields = [f for f in FIELD_LABELS]

    def sheet(ws, headers, rows):
        ws.append([excel_safe(h) for h in headers])
        for c in ws[1]:
            c.font, c.fill = head_font, head_fill
        for r in rows:
            ws.append([excel_safe(c) for c in r])
        ws.freeze_panes = "A2"
        for col in ws.columns:
            ws.column_dimensions[col[0].column_letter].width = min(40, max(10, max(len(str(c.value or "")) for c in col) + 2))

    from .xlsx_views import write_cross_sheet, write_profile_sheet, write_summary_sheet
    write_summary_sheet(wb.active, ctx)  # 第一頁：本週摘要（11/30 使用者回饋：新增與更新要一目了然）
    write_compare_sheet(wb.create_sheet("比較表"), ctx)
    ws = wb.create_sheet(f"{ctx.get('period_label', '今日')}明細")
    rows = []
    for kind, items in [("新機", ctx.get("new_panels_flat", ctx["new_panels"])), ("更新", ctx.get("updates_flat", ctx["updates"])),
                        ("傳聞證實", ctx.get("confirmed_flat", ctx["confirmed"])), ("傳聞", ctx.get("rumor_panels_flat", ctx["rumor_panels"]))]:
        for r in items:
            s, rec = r["spec"], r["record"]
            rows.append([kind, r["confidence"]] + [_xl(s.get(f)) for f in fields]
                        + [rec.get("ppi"), rec.get("aspect_ratio"), rec.get("density_class"), r["changes"], r["source_name"], r["source_url"]])
    heads = ["類型", "可信度", "變更"] + [xl_head(f) for f in fields] + ["PPI", "長寬比", "像素密度", "來源", "網址"]
    rows = [r[:2] + [r[-3]] + r[2:-3] + r[-2:] for r in rows]  # 「變更」移到第三欄
    keep = [j for j in range(len(heads)) if j < 3 or heads[j] in ("品牌", "機型", "來源", "網址") or any(r[j] not in (None, "") for r in rows)]
    sheet(ws, [heads[j] for j in keep], [[r[j] for j in keep] for r in rows])  # 本期全部空白的欄位不列
    ws.auto_filter.ref = ws.dimensions
    kind_fill = {"新機": "E2F0D9", "更新": "FFF2CC", "傳聞證實": "DDEBF7", "傳聞": "EDE7F6"}
    for row in ws.iter_rows(min_row=2, max_col=1):
        if row[0].value in kind_fill:
            row[0].fill = PatternFill("solid", fgColor=kind_fill[row[0].value])
    ws.column_dimensions["C"].width = 40
    ws.freeze_panes = "E2"

    ws2 = wb.create_sheet("全部面板紀錄")
    sheet(ws2, ["可信度"] + [xl_head(f) for f in fields]
          + ["表面代碼", "面板廠（含推算）", "PPI", "長寬比", "像素密度", "首次出現", "最後更新", "來源", "網址", "查核標記"],
          [[rec.confidence.label] + [_xl(getattr(rec.spec, f)) for f in fields]
           + [derive.surface_code(rec.spec.surface) or "", (f"{rec.maker}（推算）" if rec.panel_maker_inferred else rec.maker) or "",
              rec.ppi, rec.aspect_ratio, rec.density_class, rec.first_seen.strftime("%Y-%m-%d"),
              rec.last_updated.strftime("%Y-%m-%d"), rec.source_name, rec.source_url, "；".join(rec.flags)]
           for rec in db.all_panels()])
    ws2.auto_filter.ref = ws2.dimensions

    m = ctx.get("matrix")
    if m:
        ws4 = wb.create_sheet("品牌×面板廠")
        sheet(ws4, ["品牌"] + m["makers"], [[r["brand"]] + r["cells"] for r in m["rows"]])
    if ctx.get("watch"):
        from .enrich import watch_items, watch_matches
        ws7 = wb.create_sheet("關注機型")
        items = watch_items(ctx.get("_cfg") or {})
        rows7 = []
        for rec in db.all_panels():
            item = next((i for i in items if watch_matches(i, rec.spec)), None)
            if item and rec.confidence.rank >= Confidence.C.rank:
                rows7.append([item["name"], rec.confidence.label, "%d/%d" % analytics.completeness(rec)]
                             + [_xl(getattr(rec.spec, f)) for f in fields]
                             + [rec.ppi, rec.last_updated.strftime("%Y-%m-%d"), rec.source_name, rec.source_url])
        sheet(ws7, ["關注項目", "可信度", "完整度"] + [xl_head(f) for f in fields] + ["PPI", "最後更新", "來源", "網址"],
              sorted(rows7, key=lambda r: (r[0], r[4] or "")))
        ws7.auto_filter.ref = ws7.dimensions
    qt = ctx.get("quarterly")
    if qt and qt["dims"]:
        ws8 = wb.create_sheet("季度趨勢")
        rows8 = []
        for d in qt["dims"]:
            for row in d["rows"]:
                for b in d["buckets"]:
                    share = row["share"].get(b)
                    rows8.append([d["name"], row["quarter"], row["n"], b, row["counts"].get(b, 0),
                                  round(share * 100, 1) if share is not None else None,
                                  d["shift"].get(b) if row is d["rows"][-1] else None])
        sheet(ws8, ["項目", "季度", "有標示的機型數", "分類", "款數", "占比 %", "季變化（百分點）"], rows8)
        ws8.auto_filter.ref = ws8.dimensions
        write_trend_charts(wb.create_sheet("季度趨勢圖"), qt)
    if ctx.get("cross"):
        write_cross_sheet(wb.create_sheet("交叉分析"), ctx)
    if ctx.get("profile"):
        write_profile_sheet(wb.create_sheet("綜合比較"), ctx)
    ws6 = wb.create_sheet("平台適配")
    names = [i["name"] for i in ihv.evaluate(PanelSpec())]
    # DI-109（12-29）：刷新率空白不接「Hz」；本期新機、關注機型排前面，五欄全是「?」的排最後；全部機型照樣都在
    new_keys = {c["record"]["key"] for c in ctx.get("new_panels_flat", ctx.get("new_panels", [])) if c.get("record")}
    from .enrich import watch_items, watch_matches
    w_items = watch_items(ctx.get("_cfg") or {}) if ctx.get("watch") else []
    rows6 = []
    for rec in db.all_panels():
        if rec.confidence.rank < Confidence.C.rank:
            continue
        ev = ihv.evaluate(rec.spec)
        scope = "本期新機" if rec.key in new_keys else ("關注" if any(watch_matches(x, rec.spec) for x in w_items) else "其他")
        screen = " ".join(x for x in [_fmt(rec.spec.size_inch), rec.spec.panel_tech or "",
                                      f"{_fmt(rec.spec.refresh_hz)}Hz" if rec.spec.refresh_hz else ""] if x)
        unknown = all(i["status"] in ("?", "—") for i in ev)
        rows6.append(((0 if scope == "本期新機" else 1 if scope == "關注" else 2) + (3 if unknown else 0),
                      [scope, rec.spec.brand, rec.spec.model, screen,
                       rec.spec.cpu_platform or "", ihv.cpu_vendor(rec.spec) or "", rec.spec.gpu or "", ihv.gpu_vendor(rec.spec) or "",
                       rec.spec.gpu_switching or ""] + [i["status"] for i in ev]
                      + ["；".join(f"{i['name']}：{i['note']}" for i in ev if i["note"])]))
    rows6.sort(key=lambda x: x[0])
    sheet(ws6, ["範圍", "品牌", "機型", "螢幕", "處理器", "處理器平台", "顯示卡", "獨顯廠商", "顯示切換"] + names + ["說明"],
          [r for _, r in rows6])
    ws6.insert_rows(1)
    ws6.cell(row=1, column=1, value="符號：✓＝文章有寫支援；✗＝寫了但對不上（例如 G-SYNC 卻不是 NVIDIA 獨顯）；?＝文章沒寫；—＝不適用（例如只有內顯）。"
                                    "排序：本期新機、關注機型在前，五項全是 ? 或 — 的排最後；全部機型都在這頁。")
    ws6.cell(row=1, column=1).font = Font(italic=True, color="555555")
    ws6.merge_cells(start_row=1, start_column=1, end_row=1, end_column=min(12, ws6.max_column))
    ws6.freeze_panes = "B3"
    ws6.auto_filter.ref = f"A2:{get_column_letter(ws6.max_column)}{ws6.max_row}"
    if ctx.get("mentions"):
        ws5 = wb.create_sheet("技術提及率")
        sheet(ws5, ["技術", "說明", f"{ctx.get('period_label', '本期')}款數", f"{ctx.get('period_label', '本期')}提及率", "前 30 天提及率"],
              [[r["feature"], r["desc"], r["count"], r["share"], r["base_share"]] for r in ctx["mentions"]])

    # 人工更正範本：本期新機與關注機型先填好品牌、機型、比對尺寸與解析度，使用者只要填知道的規格
    from .corrections import write_template
    prefill, seen_rows = [], set()
    for r in [x for seg in ctx.get("compare_new") or [] for x in seg["rows"]] + list((ctx.get("watch_cmp") or {}).get("rows") or []):
        s = r["rec"].spec
        row = {"brand": s.brand, "model": s.model, "match_size": f"{s.size_inch:g}" if s.size_inch else "",
               "match_res": f"{s.res_w}x{s.res_h}" if s.res_w and s.res_h else ""}
        k = tuple(row.values())
        row["_current"] = current_values(r["rec"])
        if s.brand and s.model and k not in seen_rows:
            seen_rows.add(k)
            prefill.append(row)
    write_template(wb.create_sheet("人工更正", 1), prefill)  # 放在第二頁，方便找

    # DI-111（12-29）：名詞解釋從信尾搬到這裡（全部名詞都列，這期信裡出現的標「本期」）
    wsg = wb.create_sheet("名詞")
    used = {t for t, _ in ctx.get("glossary") or []}
    sheet(wsg, ["名詞", "說明", "本期信裡有"], [[t, desc, "本期" if t in used else ""] for t, desc in analytics.TERMS])
    wsg.column_dimensions["B"].width = 90

    wsf = wb.create_sheet("欄位來源")
    rows_f = []
    for rec in db.all_panels():
        if rec.confidence.rank < Confidence.C.rank:
            continue
        for f, v in rec.spec.model_dump().items():
            if f in PROV_SKIP or v in (None, [], ""):
                continue
            fs = rec.source_of(f)
            val = f"{rec.spec.res_w}×{rec.spec.res_h}" if f == "res_w" else _xl(v)
            rows_f.append([rec.spec.brand, rec.spec.model, rec.key, xl_head(f).replace("水平解析度", "解析度"), val,
                           fs.label.split("・")[0], fs.domain or fs.source, str(rec.spec.evidence.get(f) or "")[:200],
                           "、".join(rec.corroborated.get(f, [])), fs.at.strftime("%Y-%m-%d") if fs.at else "", fs.url])
    sheet(wsf, ["品牌", "機型", "紀錄代碼", "欄位", "數值", "可信度／類型", "來源網站", "原文", "佐證網站", "取得日期", "網址"], rows_f)
    wsf.auto_filter.ref = wsf.dimensions
    for col, w in (("C", 18), ("H", 50), ("K", 40)):
        wsf.column_dimensions[col].width = w

    hc = ctx.get("health")
    if hc:
        wsh = wb.create_sheet("資料查核")
        rows_h = [[sec, c["label"], c["name"], c["detail"], it]
                  for sec, key in (("運作", "ops"), ("資料", "quality")) for c in hc[key] for it in (c["notes"] or [""])]
        rows_h += [["抽樣稽核", a["confidence"], a["model"], f"{ln['field']}：{_fmt(ln['value'])}", f"原文：「{ln['quote']}」　{a['source_url']}"]
                   for a in hc["audit"] for ln in a["lines"]]
        sheet(wsh, ["類別", "狀態", "檢查項目", "結果", "明細"], rows_h)
        wsh.column_dimensions["D"].width = 50
        wsh.column_dimensions["E"].width = 80
    ws3 = wb.create_sheet("平台與產線")
    sheet(ws3, ["類別", "廠商", "項目", "分類／狀態", "摘要", "可信度", "來源", "網址"],
          [["平台", r["vendor"], r["tech"], r["category"], r["summary"], r["confidence"], r["source_name"], r["source_url"]]
           for r in ctx["platform"] + ctx["platform_rumors"]]
          + [["產線", r["maker"], f"{r['site']} {r['gen']} {r['tech']}".strip(), r["status"], r["summary"], r["confidence"], r["source_name"], r["source_url"]]
             for r in ctx["fabs"] + ctx["fab_rumors"]])
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
    return path


def build_report(db: DB, cfg: dict, llm=None) -> tuple[dict, str, Path, list[int]]:
    """產生報告。回傳（內容, HTML, Excel 路徑, 已報告的事件 id）。"""
    tz = ZoneInfo(cfg["schedule"].get("timezone", "Asia/Taipei"))
    today = datetime.now(tz)
    from .verify import rederive_all
    rederive_all(db)  # 衍生規格規則更新時，舊資料也套用新規則
    events = db.unreported_events()
    ctx = build_context(events, db, cfg, today)
    ctx["_cfg"] = cfg
    # NAS 網頁版的私人網址（GitHub Secret WEB_URL，Tailscale 才連得到；沒設就不顯示，網址不放進公開 repo）
    from .archive import safe_url
    from .config import env
    ctx["web_url"] = safe_url(env("WEB_URL")) if env("WEB_URL").lower().startswith("https://") else ""
    base = ctx["web_url"].rstrip("/")
    ctx["web_issue"] = f"{base}/issue/{ctx['date']}" if base else ""  # DI-106：「全部 N 筆」連到網頁版這一期
    ctx["web_howto"] = f"{base}/howto#glossary" if base else ""
    ctx["highlights"] = highlights(ctx, llm)
    ctx["glossary"] = []
    html = render_html(ctx)
    ctx["glossary"] = analytics.glossary_for(html)
    html = render_html(ctx)
    out = Path(cfg["report"]["output_dir"])
    out.mkdir(parents=True, exist_ok=True)
    (out / f"report-{ctx['date']}.html").write_text(html, encoding="utf-8")
    xlsx = write_excel(ctx, db, out / f"display-intel-{ctx['date']}.xlsx")
    return ctx, html, xlsx, [e["id"] for e in events]


# ---------- 比較表 ----------

SEGMENT_ORDER = ["13 吋以下", "14 吋級", "15.6 吋級", "16 吋級", "17–18 吋", "AIO", "尺寸未標示"]
# 欄位 → 數值取法、最佳方向（max / min）
BEST_RULES = {
    "refresh": (lambda s, r: s.refresh_hz, max), "response": (lambda s, r: s.response_ms, min),
    "sdr": (lambda s, r: s.sdr_nits, max), "hdr": (lambda s, r: s.hdr_peak_nits, max),
    "p3": (lambda s, r: s.dci_p3_pct, max), "srgb": (lambda s, r: s.srgb_pct, max),
    "adobe": (lambda s, r: s.adobe_rgb_pct, max), "ntsc": (lambda s, r: s.ntsc_pct, max), "ppi": (lambda s, r: r.ppi, max),
}


def _segment(rec: PanelRecord) -> str:
    return analytics._size_bucket(rec) or "尺寸未標示"


def compare_row(rec: PanelRecord, label: str = "", option: str = "", extra: dict | None = None) -> dict:
    s = rec.spec
    code = derive.surface_code(s.surface)
    gamut = [f"P3 {s.dci_p3_pct:g}%" if s.dci_p3_pct else "", f"sRGB {s.srgb_pct:g}%" if s.srgb_pct else "",
             f"Adobe {s.adobe_rgb_pct:g}%" if s.adobe_rgb_pct else "", f"NTSC {s.ntsc_pct:g}%" if s.ntsc_pct else ""]
    maker = rec.maker
    k, t = analytics.completeness(rec)
    return {
        "rec": rec, "label": label, "option": option, "segment": _segment(rec),
        "size": (f'{rec.size_corrected:g}"*' if rec.size_corrected else f'{s.size_inch:g}"') if s.size_inch
                else (f'{rec.size_inferred:g}"*' if rec.size_inferred else "—"),
        "tech": s.panel_tech or "—",
        "res": f"{s.res_w}×{s.res_h}" if s.res_w and s.res_h else (f"{rec.res_inferred}*" if rec.res_inferred else "—"), "aspect": rec.aspect_ratio if rec.aspect_ratio and len(rec.aspect_ratio) <= 5 else "",
        "refresh": f"{s.refresh_hz:g}Hz" if s.refresh_hz else "—",
        "response": f"{s.response_ms:g}ms" if s.response_ms else "",
        "sdr": f"{s.sdr_nits:g}" if s.sdr_nits else "—", "hdr": f"{s.hdr_peak_nits:g}" if s.hdr_peak_nits else "",
        "gamut": [g for g in gamut if g] or ["—"],
        "surface": code or ((s.surface[:14] + ("…" if len(s.surface) > 14 else "")) if s.surface else "—"),
        "maker": (f"{maker}*" if rec.panel_maker_inferred else maker) if maker else "—",
        "panel_model": s.panel_model or "",
        "touch": "觸控" if s.touch else "", "price": price_text(s),
        "score": f"{k}/{t}", "score_pct": round(k / t * 100),
        "best": set(), "source_url": rec.source_url,
        "cells": spec_cells(rec),
        "marks": {k: (m, rec.source_of(f).label) for k, f in CMP_FIELDS.items()
                  if getattr(s, f) not in (None, [], "") and (m := source_mark(rec.source_of(f)))},
        **(extra or {}),
    }


# ---------- 比較表固定欄位（一欄一項規格，單位在表頭，電腦版與手機版共用）----------
TECH_SHORT = {"IPS LCD": "IPS", "VA LCD": "VA", "Mini LED LCD": "Mini LED", "OLED": "OLED", "Tandem OLED": "Tandem"}


def _num(v) -> str:
    return f"{v:g}" if v else ""


def _size_cell(rec: PanelRecord) -> str:
    s = rec.spec
    if s.size_inch:
        return f"{rec.size_corrected:g}*" if rec.size_corrected else f"{s.size_inch:g}"
    return f"{rec.size_inferred:g}*" if rec.size_inferred else ""


def _res_cell(rec: PanelRecord) -> str:
    s = rec.spec
    if s.res_w and s.res_h:
        return f"{s.res_w}×{s.res_h}"
    return f"{rec.res_inferred}*" if rec.res_inferred else ""


GAMUT_STDS = [("p3", "P3", "dci_p3_pct"), ("srgb", "sRGB", "srgb_pct"), ("adobe", "Adobe", "adobe_rgb_pct"), ("ntsc", "NTSC", "ntsc_pct")]


def _gamut(rec: PanelRecord) -> list[tuple[str, str]]:
    """文章寫了哪些色域標準就列哪些（照原文，不換算）：[(最佳值代碼, "P3 100")]。"""
    return [(k, f"{label} {getattr(rec.spec, f):g}") for k, label, f in GAMUT_STDS if getattr(rec.spec, f)]


def _surface_cell(rec: PanelRecord) -> str:
    s = rec.spec.surface
    return derive.surface_code(s) or ((s[:9] + "…") if s and len(s) > 9 else (s or ""))


def _maker_cell(rec: PanelRecord) -> str:
    return (f"{rec.maker}*" if rec.panel_maker_inferred else rec.maker) if rec.maker else ""


def _tech_cell(rec: PanelRecord) -> str:
    return TECH_SHORT.get(rec.spec.panel_tech or "", rec.spec.panel_tech or "")


# 電腦版：一排一個選配。(欄位代碼, 表頭, 單位, 欄寬 %)
DESKTOP_COLS = [("size", "尺寸", "吋", 6), ("tech", "面板", "", 9), ("res", "解析度", "", 13), ("refresh", "刷新", "Hz", 7),
                ("response", "反應", "ms", 6), ("sdr", "SDR", "nits", 7), ("hdr", "HDR", "nits", 7), ("gamut", "色域", "%", 17),
                ("surface", "表面", "", 9), ("touch", "觸控", "", 5), ("maker", "面板廠", "", 14)]
# DI-106（12-29）：信裡的比較表電腦、手機同一份：一個選配兩排、每排 6 格（電腦版的 11 項規格都在）
MAIL_GRID = [[("sizetech", "尺寸／面板", "吋", 1), ("res", "解析度", "", 1), ("refresh", "刷新", "Hz", 1), ("response", "反應", "ms", 1),
              ("sdr", "SDR", "nits", 1), ("hdr", "HDR", "nits", 1)],
             [("gamut", "色域", "%", 2), ("surface", "表面", "", 1), ("touch", "觸控", "", 1), ("maker", "面板廠", "", 2)]]
# 手機版：一個選配兩排、每排 4 格，上下排欄位固定（網頁版與舊信用）
MOBILE_GRID = [[("sizetech", "尺寸／面板", "吋"), ("res", "解析度", ""), ("refresh", "刷新", "Hz"), ("sdr", "亮度", "nits")],
               [("gamut", "色域", "%"), ("surface", "表面", ""), ("maker", "面板廠", ""), ("touch", "觸控", "")]]


def spec_cells(rec: PanelRecord) -> dict[str, dict]:
    """比較表每一格：text（電腦版）、mtext（手機版）、best（最佳值代碼）、mark（出處記號代碼）。"""
    s = rec.spec
    size, tech = _size_cell(rec), _tech_cell(rec)
    gam = _gamut(rec)
    cell = lambda text, best=None, mark=None, mtext=None: {"text": text, "mtext": text if mtext is None else mtext,
                                                          "best": best, "mark": mark}
    return {
        "size": cell(size, None, "size"), "tech": cell(tech, None, "tech"),
        "sizetech": cell(" ".join(x for x in [f'{size}"' if size else "", tech] if x), None, "size"),
        "res": cell(_res_cell(rec), None, "res"),
        "refresh": cell(_num(s.refresh_hz), "refresh", "refresh"),
        "response": cell(_num(s.response_ms), "response", "response"),
        "sdr": cell(_num(s.sdr_nits), "sdr", "sdr"), "hdr": cell(_num(s.hdr_peak_nits), "hdr", "hdr"),
        "gamut": cell(" / ".join(t for _, t in gam), gam[0][0] if gam else None, gam[0][0] if gam else None,
                      gam[0][1] if gam else ""),
        "surface": cell(_surface_cell(rec), None, "surface"),
        "touch": cell("✓" if s.touch else ("✗" if s.touch is False else ""), None, "touch"),
        "maker": cell(_maker_cell(rec), None, "maker", _maker_cell(rec).replace("Samsung Display", "SDC").replace("LG Display", "LGD")),
    }


def mark_best(rows: list[dict]):
    """在同一組裡標出各欄最佳值（同分都標；少於 2 個有效值不標）。"""
    for key, (get, pick) in BEST_RULES.items():
        vals = [(get(r["rec"].spec, r["rec"]), r) for r in rows]
        vals = [(v, r) for v, r in vals if v]
        if len(vals) < 2:
            continue
        best = pick(v for v, _ in vals)
        for v, r in vals:
            if v == best:
                r["best"].add(key)


def comparison(groups: list[dict]) -> list[dict]:
    """把（已依機型合併的）卡片轉成比較表，依尺寸級距分組。"""
    segs: dict[str, list] = {}
    for c in groups:
        opts = c.get("options") or [c]
        for i, o in enumerate(opts):
            row = compare_row(o["rec"], f"{c['brand']} {c['model']}" if i == 0 else "",
                              f"選配 {i + 1}" if len(opts) > 1 else "", {"tags": c.get("tags", []) if i == 0 else []})
            segs.setdefault(row["segment"], []).append(row)
    out = []
    for name in sorted(segs, key=lambda x: SEGMENT_ORDER.index(x) if x in SEGMENT_ORDER else 99):
        mark_best(segs[name])
        _stripe(segs[name])
        out.append({"name": name, "rows": segs[name]})
    return out


def _stripe(rows: list[dict]):
    """同一款機型的選配同底色，機型之間交替，方便閱讀。"""
    on = True
    for r in rows:
        if r["label"]:
            on = not on
        r["stripe"] = on


def _generation(model: str | None) -> tuple:
    """機型名稱裡的世代：(Gen 數字, 年份)。例如 ThinkPad X1 Carbon Gen 13 → (13, 0)；MacBook Air 2022 → (0, 2022)。"""
    import re
    m = re.search(r"\bgen(?:eration)?\s*(\d{1,2})\b|第\s*(\d{1,2})\s*代", model or "", re.I)
    y = re.search(r"\b(20[1-3]\d)\b", model or "")
    return (int(m.group(1) or m.group(2)) if m else 0, int(y.group(1)) if y else 0)


def watch_comparison(db: DB, cfg: dict, records: list[PanelRecord], updated_keys: set[str]) -> dict:
    """關注機型比較表：每個關注項目取資料最完整的選配；尚未建檔的列在 pending。"""
    from .enrich import watch_items, watch_matches
    rows, pending = [], []
    for item in watch_items(cfg):
        recs = [r for r in records if watch_matches(item, r.spec) and r.confidence.rank >= Confidence.C.rank]
        if not recs:
            pending.append({"name": item["name"], "status": "查無規格頁，下次回查" if db.watch_last_checked(item["name"]) else "排隊建檔中"})
            continue
        best = max(recs, key=lambda r: analytics.completeness(r)[0])
        models = list(dict.fromkeys(r.spec.model for r in recs if r.spec.model))
        rows.append(compare_row(best, item["name"], f"{len(recs)} 種選配" if len(recs) > 1 else "",
                                {"updated": any(r.key in updated_keys for r in recs), "models": "、".join(models[:3])}))
    mark_best(rows)
    _stripe(rows)
    return {"rows": rows, "pending": pending}


# ---------- Excel 季度趨勢圖 ----------

def write_trend_charts(ws, qt: dict):
    """每個趨勢項目一張 100% 堆疊橫條圖（Excel 原生圖表，可再編輯）。左邊是資料表，右邊是圖。"""
    from openpyxl.chart import BarChart, Reference
    ws["A1"] = "季度趨勢圖（各季新機規格占比 %；只計算有標示該規格的機型）"
    ws["A1"].font = Font(bold=True, size=13, color="1F3A5F")
    ws["A2"] = ("最右欄「季變化」＝最新一季減前一季（百分點）。n 少於 20 的季度用灰字。"
                "這是「被報導的新機」，不是出貨市佔；兩項規格一起看請到「交叉分析」。")
    ws["A2"].font = Font(italic=True, color="7F7F7F")
    head_fill = PatternFill("solid", fgColor="D9E1F2")
    row = 4
    for d in qt.get("dims", []):
        legend = d.get("legend") or [{"name": b, "color": SERIES_COLORS[i % len(SERIES_COLORS)]} for i, b in enumerate(d["buckets"])]
        names = [l["name"] for l in legend]
        hc = ws.cell(row=row, column=1, value=excel_safe(d["name"]))
        hc.font, hc.fill = Font(bold=True, color="FFFFFF"), PatternFill("solid", fgColor="1F3A5F")
        for j, n in enumerate(names, 2):
            c = ws.cell(row=row, column=j, value=excel_safe(n))
            c.font, c.fill, c.alignment = Font(bold=True), head_fill, Alignment(horizontal="center", wrap_text=True)
        for i, r in enumerate(d["rows"], 1):
            small = r["n"] < 20
            ws.cell(row=row + i, column=1, value=excel_safe(f"{r['quarter']}（n={r['n']}）")).font = Font(color="7F7F7F" if small else "000000")
            seg = {s["name"]: s["pct"] for s in r.get("segments", [])}
            for j, n in enumerate(names, 2):
                c = ws.cell(row=row + i, column=j, value=seg.get(n, 0))
                c.number_format, c.alignment = "0.0", Alignment(horizontal="center")
                if small:
                    c.font = Font(color="7F7F7F", italic=True)
        n_rows = len(d["rows"])
        if d.get("shift"):  # 季變化（百分點）：增加綠字、減少紅字
            sr = row + n_rows + 1
            ws.cell(row=sr, column=1, value="季變化（百分點）").font = Font(bold=True)
            for j, l in enumerate(legend, 2):
                v = d["shift"].get(l.get("bucket", l["name"]), d["shift"].get(l["name"]))
                if v is None:
                    continue
                c = ws.cell(row=sr, column=j, value=v)
                c.number_format, c.alignment = '+0;-0;0', Alignment(horizontal="center")
                c.font = Font(bold=True, color="00843D" if v > 0 else "C00000" if v < 0 else "7F7F7F")
        chart = BarChart()
        chart.type, chart.grouping, chart.overlap, chart.gapWidth = "bar", "percentStacked", 100, 60
        chart.title = f"{d['name']}（占比 %）"
        chart.y_axis.crosses = "max"  # 季度由上而下排時，數值軸移到下方，不再和標題重疊
        chart.y_axis.majorGridlines = None
        chart.x_axis.scaling.orientation = "maxMin"  # 季度由上而下依時間排列
        chart.x_axis.delete = chart.y_axis.delete = False  # 新版 Excel 預設會隱藏 openpyxl 圖表的座標軸
        chart.legend.position = "b"
        chart.height, chart.width = 5.5 + 1.0 * n_rows, 16
        data = Reference(ws, min_col=2, max_col=1 + len(names), min_row=row, max_row=row + n_rows)
        cats = Reference(ws, min_col=1, min_row=row + 1, max_row=row + n_rows)
        chart.add_data(data, titles_from_data=True)
        chart.set_categories(cats)
        for s, l in zip(chart.series, legend):
            s.graphicalProperties.solidFill = l["color"].lstrip("#")
            s.graphicalProperties.line.solidFill = "FFFFFF"
        ws.add_chart(chart, f"{get_column_letter(len(names) + 3)}{row}")
        row += max(n_rows + 4, int(chart.height * 2) + 2)
    ws.column_dimensions["A"].width = 18
    for c in range(2, 10):
        ws.column_dimensions[get_column_letter(c)].width = 14
    ws.page_setup.orientation = "landscape"
    ws.page_setup.fitToWidth, ws.page_setup.fitToHeight = 1, 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    return ws


# ---------- Excel 比較表（第一個工作表） ----------

def _j(v) -> str:
    if v is None or v == "" or v == []:
        return ""
    if isinstance(v, list):
        return "、".join(map(str, v))
    if isinstance(v, bool):
        return "有" if v else "無"
    return _fmt(v)


# (群組, 欄名, 取值, 最佳方向 max/min/None, 欄寬)
COMPARE_COLUMNS = [
    ("基本", "機型", lambda r: r["label"], None, 26),
    ("基本", "選配", lambda r: r["option"], None, 9),
    ("基本", "尺寸", lambda r: r["rec"].size_corrected or r["rec"].spec.size_inch or r["rec"].size_inferred, None, 7),
    ("基本", "面板", lambda r: r["rec"].spec.panel_tech, None, 9),
    ("基本", "解析度", lambda r: r["res"] if r["res"] != "—" else "", None, 12),
    ("基本", "長寬比", lambda r: r["aspect"], None, 8),
    ("基本", "PPI", lambda r: r["rec"].ppi, max, 7),
    ("基本", "起價", lambda r: r["price"], None, 16),
    ("基本", "價格帶", lambda r: analytics._price_bucket(r["rec"]), None, 14),
    ("動態", "刷新率 Hz", lambda r: r["rec"].spec.refresh_hz, max, 9),
    ("動態", "反應 ms", lambda r: r["rec"].spec.response_ms, min, 8),
    ("動態", "VRR", lambda r: _j(r["rec"].spec.vrr_range) or _j(r["rec"].spec.vrr_tech), None, 12),
    ("亮度與色彩", "SDR nits", lambda r: r["rec"].spec.sdr_nits, max, 9),
    ("亮度與色彩", "HDR nits", lambda r: r["rec"].spec.hdr_peak_nits, max, 9),
    ("亮度與色彩", "DCI-P3 %", lambda r: r["rec"].spec.dci_p3_pct, max, 8),
    ("亮度與色彩", "sRGB %", lambda r: r["rec"].spec.srgb_pct, max, 8),
    ("亮度與色彩", "Adobe %", lambda r: r["rec"].spec.adobe_rgb_pct, max, 8),
    ("亮度與色彩", "NTSC %", lambda r: r["rec"].spec.ntsc_pct, max, 8),
    ("亮度與色彩", "ΔE", lambda r: r["rec"].spec.delta_e, min, 6),
    ("亮度與色彩", "色深", lambda r: r["rec"].spec.color_depth_desc or (f"{r['rec'].spec.color_depth_bit}-bit" if r["rec"].spec.color_depth_bit else ""), None, 10),
    ("表面與光學", "表面", lambda r: derive.surface_code(r["rec"].spec.surface) or "", None, 8),
    ("表面與光學", "表面原文", lambda r: r["rec"].spec.surface, None, 16),
    ("表面與光學", "反射率 %", lambda r: r["rec"].spec.reflectance_pct, min, 8),
    ("表面與光學", "均勻度 %", lambda r: r["rec"].spec.uniformity_pct, max, 8),
    ("表面與光學", "可視角", lambda r: r["rec"].spec.viewing_angle, None, 10),
    ("結構", "背板", lambda r: r["rec"].spec.backplane, None, 8),
    ("結構", "背光／調光", lambda r: " / ".join(x for x in [r["rec"].spec.backlight, r["rec"].spec.dimming] if x), None, 14),
    ("結構", "觸控", lambda r: (("觸控 " + (r["rec"].spec.touch_structure or "")).strip() if r["rec"].spec.touch
                              else ("非觸控" if r["rec"].spec.touch is False else "")), None, 12),
    ("機構", "屏佔比 %", lambda r: r["rec"].spec.screen_to_body_pct, max, 8),
    ("機構", "面板厚度 mm", lambda r: r["rec"].spec.panel_thickness_mm, min, 9),
    ("機構", "邊框", lambda r: r["rec"].spec.bezel, None, 12),
    ("機構", "鏡頭", lambda r: r["rec"].spec.camera_cutout, None, 10),
    ("介面", "eDP", lambda r: r["rec"].spec.edp_version, None, 9),
    ("介面", "VRR 最低 Hz", lambda r: r["rec"].spec.vrr_min_hz, min, 9),
    ("介面", "面板功耗 W", lambda r: r["rec"].spec.panel_power_w, min, 9),
    ("介面", "省電技術", lambda r: _j(r["rec"].spec.low_power_tech) or _j(r["rec"].spec.display_power_tech), None, 14),
    ("面板來源", "面板廠", lambda r: r["maker"] if r["maker"] != "—" else "", None, 14),
    ("面板來源", "面板型號", lambda r: r["panel_model"], None, 14),
    ("面板來源", "完整度", lambda r: r["score"], None, 7),
    ("面板來源", "可信度", lambda r: r["rec"].confidence.label, None, 9),
    ("面板來源", "網址", lambda r: r["source_url"], None, 30),
]
# 比較表欄名 → 規格欄位（儲存格註解顯示出處與原文）
COLUMN_FIELDS = {"尺寸": "size_inch", "面板": "panel_tech", "解析度": "res_w", "刷新率 Hz": "refresh_hz", "反應 ms": "response_ms",
                 "VRR": "vrr_range", "SDR nits": "sdr_nits", "HDR nits": "hdr_peak_nits", "DCI-P3 %": "dci_p3_pct",
                 "sRGB %": "srgb_pct", "Adobe %": "adobe_rgb_pct", "NTSC %": "ntsc_pct", "ΔE": "delta_e",
                 "表面": "surface", "表面原文": "surface", "反射率 %": "reflectance_pct", "均勻度 %": "uniformity_pct",
                 "可視角": "viewing_angle", "背板": "backplane", "觸控": "touch", "屏佔比 %": "screen_to_body_pct",
                 "面板厚度 mm": "panel_thickness_mm", "邊框": "bezel", "鏡頭": "camera_cutout", "eDP": "edp_version",
                 "VRR 最低 Hz": "vrr_min_hz", "面板功耗 W": "panel_power_w", "面板廠": "panel_maker", "面板型號": "panel_model"}


def source_note(rec: PanelRecord, field: str) -> str:
    fs = rec.source_of(field)
    quote = rec.spec.evidence.get(field) or ""
    lines = [f"出處：{fs.label}"]
    if field == "size_inch" and rec.size_corrected:
        lines.insert(0, f"文章寫 {rec.spec.size_inch:g} 吋，實際應為 {rec.size_corrected:g} 吋（推算："
                        + ("依面板型號" if rec.spec.panel_model else "16:9 面板標準尺寸") + "）")
    if fs.url:
        lines.append(fs.url[:120])
    if quote:
        lines.append(f"原文：「{str(quote)[:160]}」")
    if rec.corroborated.get(field):
        lines.append("佐證：" + "、".join(rec.corroborated[field]))
    return "\n".join(lines)


GROUP_COLORS = {"基本": "1F4E79", "動態": "2E75B6", "亮度與色彩": "C55A11", "表面與光學": "548235",
                "結構": "7030A0", "機構": "806000", "介面": "2F5597", "面板來源": "404040"}


def write_compare_sheet(ws, ctx: dict):
    """比較表：兩層表頭（欄位群組）、依尺寸分段、同段最佳值標綠、機型交替底色。"""
    ws.title = "比較表"
    white = Font(bold=True, color="FFFFFF")
    center = Alignment(horizontal="center", vertical="center", wrap_text=True)
    best_fill, best_font = PatternFill("solid", fgColor="C6EFCE"), Font(bold=True, color="006100")
    stripe_fill = PatternFill("solid", fgColor="F2F2F2")
    sec_fill, seg_fill = PatternFill("solid", fgColor="DDEBF7"), PatternFill("solid", fgColor="FFF2CC")
    thin = Side(style="thin", color="BFBFBF")
    n = len(COMPARE_COLUMNS)

    # 第 1–2 列：群組表頭＋欄名
    col = 1
    for i, (grp, name, _, _, width) in enumerate(COMPARE_COLUMNS, 1):
        fill = PatternFill("solid", fgColor=GROUP_COLORS.get(grp, "404040"))
        for row, val in ((1, grp), (2, name)):
            c = ws.cell(row=row, column=i, value=val)
            c.font, c.fill, c.alignment = white, fill, center
        ws.column_dimensions[get_column_letter(i)].width = width
    start = 1
    for i in range(1, n + 2):
        if i > n or COMPARE_COLUMNS[i - 1][0] != COMPARE_COLUMNS[start - 1][0]:
            if i - 1 > start:
                ws.merge_cells(start_row=1, start_column=start, end_row=1, end_column=i - 1)
            start = i
    ws.row_dimensions[2].height = 30
    ws.freeze_panes = "C3"

    def section(title, fill):
        r = ws.max_row + 1
        ws.cell(row=r, column=1, value=excel_safe(title)).font = Font(bold=True, size=12 if fill is sec_fill else 11)
        for i in range(1, n + 1):
            ws.cell(row=r, column=i).fill = fill
        ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=n)

    def best_cols(rows):
        out = {}
        for idx, (_, _, get, pick, _) in enumerate(COMPARE_COLUMNS):
            if pick is None:
                continue
            vals = [(get(r), id(r)) for r in rows]
            vals = [(v, k) for v, k in vals if isinstance(v, (int, float)) and v]
            if len(vals) < 2:
                continue
            b = pick(v for v, _ in vals)
            out[idx] = {k for v, k in vals if v == b}
        return out

    def table(rows):
        best = best_cols(rows)
        for r in rows:
            ws.append([excel_safe("" if (v := get(r)) is None else v) for _, _, get, _, _ in COMPARE_COLUMNS])
            rr = ws.max_row
            for idx in range(n):
                c = ws.cell(row=rr, column=idx + 1)
                c.border = Border(bottom=thin)
                c.alignment = Alignment(vertical="center", wrap_text=COMPARE_COLUMNS[idx][4] >= 12)
                if r.get("stripe"):
                    c.fill = stripe_fill
                if id(r) in best.get(idx, ()):
                    c.fill, c.font = best_fill, best_font
                fld = COLUMN_FIELDS.get(COMPARE_COLUMNS[idx][1])
                if fld and getattr(r["rec"].spec, fld) not in (None, [], "") and c.value not in (None, ""):
                    cm = Comment(source_note(r["rec"], fld), "display-intel")
                    cm.width, cm.height = 320, 110
                    c.comment = cm
                    if source_mark(r["rec"].source_of(fld)):
                        c.font = Font(color="B4580A", bold=c.font.bold)
            if r["label"]:
                ws.cell(row=rr, column=1).font = Font(bold=True)
            url = safe_href(r.get("source_url"))  # DI-100
            if url:
                c = ws.cell(row=rr, column=n)
                c.hyperlink, c.font = url, Font(color="0563C1", underline="single")

    period = ctx.get("period_label", "本期")
    segs = ctx.get("compare_new") or []
    section(f"{period}新機（依尺寸分段；綠底＝同段最佳；* 為由面板型號推算）", sec_fill)
    if not segs:
        section("（本期沒有新機）", PatternFill(fill_type=None))
    for seg in segs:
        section(f"▸ {seg['name']}（{len({r['rec'].spec.model for r in seg['rows']})} 款）", seg_fill)
        table(seg["rows"])
    w = ctx.get("watch_cmp") or {}
    if w.get("rows") or w.get("pending"):
        ws.append([])
        section("關注機型（每個項目取資料最完整的選配；綠底＝關注清單中最佳）", sec_fill)
        table(w.get("rows", []))
        if w.get("pending"):
            ws.append(["尚未建檔：" + "、".join(f"{p['name']}（{p['status']}）" for p in w["pending"])])
            ws.cell(row=ws.max_row, column=1).font = Font(italic=True, color="7F7F7F")
    ws.append([])
    ws.append(["說明：空白＝文章沒寫（不是不支援）；表面代碼 AG 霧面、AGLR 抗眩光低反射、AR 抗反射、BV 亮面。"
               "滑鼠移到數值上可看出處與原文；橘字＝傳聞、面板原廠規格或人工更正。"])
    ws.cell(row=ws.max_row, column=1).font = Font(italic=True, color="7F7F7F")
    return ws


# ---------------------------------------------------------------- I67／I68：週摘要草稿、主題簡報大綱（只新增；不經 AI、不寄信）
# 只用既有資料以規則組字，給網頁放進可編輯的 <textarea>。不改 build_report、render_html、highlights 的行為。

DRAFT_SECTIONS = [("new", "新機"), ("updated", "規格更新"), ("rumor_confirmed", "傳聞證實"), ("rumor", "傳聞（未證實）")]
DRAFT_NAMES_MAX, DRAFT_ROWS_MAX, OUTLINE_MODELS_MAX = 6, 3, 8
DRAFT_NOTE = "（草稿由程式依本期既有資料組成，未經 AI；不會自動寄出，請自行檢查修改後再使用。）"


def _draft_names(cards: list[dict], limit: int = DRAFT_NAMES_MAX) -> str:
    names = [" ".join(x for x in [c.get("brand") or "", c.get("model") or ""] if x) or "（無機型名）" for c in cards]
    return "、".join(names[:limit]) + (f" 等 {len(names)} 款" if len(names) > limit else "")


def weekly_summary_draft(issue: dict | None, date: str, top: list[str] | None = None) -> str:
    """I67：一期週報（archive.build_issue 的結果）→ 純文字週摘要草稿：本期計數＋重點條列。
    top：網頁算好的「本期 3 個重點」標題（issue_top3，程式挑），有就放最前面。沒有這一期回「無資料」。"""
    if not issue:
        return f"顯示器情報週摘要（草稿）｜{date or '—'} 期\n\n無資料：找不到這一期週報。\n"
    sec = issue.get("sections") or {}
    counts = issue.get("counts") or {}
    lines = [f"顯示器情報週摘要（草稿）｜{date} 期", ""]
    parts = [f"{label} {len(sec.get(k) or [])} 款" for k, label in DRAFT_SECTIONS]
    parts += [f"面板廠產線 {counts.get('fab', len(issue.get('fab') or []))} 則",
              f"平台 {counts.get('platform', len(issue.get('platform') or []))} 則",
              f"產業 {counts.get('industry', len(issue.get('industry') or []))} 則"]
    lines += ["本期計數：" + "、".join(parts), ""]
    if top:
        lines.append("本期重點（程式挑選）：")
        lines += [f"- {t}" for t in top if t]
        lines.append("")
    lines.append("本期重點條列：")
    n0 = len(lines)
    for k, label in DRAFT_SECTIONS:
        cards = sec.get(k) or []
        if cards:
            lines.append(f"- {label}（{len(cards)} 款）：{_draft_names(cards)}")
    for r in (issue.get("fab") or [])[:DRAFT_ROWS_MAX]:
        head = " ".join(x for x in [r.get("maker") or "", r.get("site") or ""] if x) or "面板廠"
        st = f"（{r['status']}）" if r.get("status") else ""
        lines.append(f"- 產線：{head}{st}" + (f"：{(r.get('summary') or '')[:80]}" if r.get("summary") else ""))
    for r in (issue.get("platform") or [])[:DRAFT_ROWS_MAX]:
        head = " ".join(x for x in [r.get("vendor") or "", r.get("tech") or ""] if x) or "平台"
        lines.append(f"- 平台：{head}" + (f"：{(r.get('summary') or '')[:80]}" if r.get("summary") else ""))
    for r in (issue.get("industry") or [])[:DRAFT_ROWS_MAX]:
        lines.append(f"- 產業：{(r.get('title') or '')[:80]}")
    if len(lines) == n0:
        lines.append("- 本期沒有新機、更新、產線、平台或產業消息。")
    lines += ["", DRAFT_NOTE]
    return "\n".join(lines) + "\n"


def topic_outline(title: str, recs: list[PanelRecord] | None = None, issue: dict | None = None) -> str:
    """I68：選定主題 → 純文字簡報大綱（標題、重點、代表機型）。
    recs：這個主題的機型（呼叫端已排除待確認 E）；issue：主題是「某一期」時給 archive.build_issue 的結果。
    沒有資料明寫「無資料」。只用文章寫的數值，不推算、不經 AI。"""
    head = f"簡報大綱：{title}"
    if issue is not None:
        sec = issue.get("sections") or {}
        cards = [c for k, _ in DRAFT_SECTIONS for c in (sec.get(k) or [])]
        if not cards and not any(issue.get(k) for k in ("fab", "platform", "industry")):
            return f"{head}\n\n無資料：這一期沒有可用的內容。\n"
        out = [head, "", "一、本期概況"]
        out += [f"- {label}：{len(sec.get(k) or [])} 款" for k, label in DRAFT_SECTIONS]
        out += [f"- 面板廠產線 {len(issue.get('fab') or [])} 則、平台 {len(issue.get('platform') or [])} 則、"
                f"產業 {len(issue.get('industry') or [])} 則", "", "二、重點"]
        n0 = len(out)
        for r in (issue.get("fab") or [])[:DRAFT_ROWS_MAX]:
            out.append("- 產線：" + " ".join(x for x in [r.get("maker") or "", r.get("site") or "", r.get("status") or ""] if x))
        for r in (issue.get("platform") or [])[:DRAFT_ROWS_MAX]:
            out.append("- 平台：" + " ".join(x for x in [r.get("vendor") or "", r.get("tech") or ""] if x))
        for r in (issue.get("industry") or [])[:DRAFT_ROWS_MAX]:
            out.append(f"- 產業：{(r.get('title') or '')[:80]}")
        if len(out) == n0:
            out.append("- 無資料")
        out += ["", "三、代表機型"]
        out += [f"- {c.get('brand') or ''} {c.get('model') or ''}｜{c.get('screen') or '螢幕規格未寫'}".replace("  ", " ")
                for c in cards[:OUTLINE_MODELS_MAX]] or ["- 無資料"]
        return "\n".join(out + ["", DRAFT_NOTE]) + "\n"
    recs = [r for r in (recs or []) if r.confidence != Confidence.E]
    if not recs:
        return f"{head}\n\n無資料：目前資料裡沒有這個主題的機型。\n"
    rumor = sum(1 for r in recs if r.confidence == Confidence.D)
    out = [head, "", "一、概況", f"- 共 {len(recs)} 款" + (f"（其中傳聞 D {rumor} 款）" if rumor else "")]
    techs: dict[str, int] = {}
    for r in recs:
        if r.spec.panel_tech:
            techs[r.spec.panel_tech] = techs.get(r.spec.panel_tech, 0) + 1
    out.append("- 面板技術：" + ("、".join(f"{t} {n} 款" for t, n in sorted(techs.items(), key=lambda x: (-x[1], x[0])))
                                if techs else "文章沒寫"))
    sizes = sorted(s for s in (r.spec.size_inch or r.size_inferred for r in recs) if s)
    out.append(f"- 尺寸：{sizes[0]:g}–{sizes[-1]:g} 吋" if sizes and sizes[0] != sizes[-1]
               else (f"- 尺寸：{sizes[0]:g} 吋" if sizes else "- 尺寸：文章沒寫"))
    out += ["", "二、重點"]
    n0 = len(out)
    for label, get, unit in (("刷新率最高", lambda r: r.spec.refresh_hz, "Hz"), ("SDR 亮度最高", lambda r: r.spec.sdr_nits, "nits"),
                             ("PPI 最高", lambda r: r.ppi, "PPI")):
        vals = [(get(r), r) for r in recs if isinstance(get(r), (int, float)) and get(r) > 0]
        if vals:
            v, r = max(vals, key=lambda x: (x[0], x[1].key))
            out.append(f"- {label}：{r.spec.brand or ''} {r.spec.model or ''}（{v:g} {unit}）".replace("  ", " "))
    newest = max(recs, key=lambda r: (r.first_seen, r.key))
    out.append(f"- 最近加入：{newest.spec.brand or ''} {newest.spec.model or ''}（{newest.first_seen:%Y-%m-%d} 第一次看到）"
               .replace("  ", " "))
    if len(out) == n0:
        out.append("- 無資料")
    out += ["", "三、代表機型（最近更新在前）"]
    for r in sorted(recs, key=lambda r: (-r.last_updated.timestamp(), r.key))[:OUTLINE_MODELS_MAX]:
        s = r.spec
        size = s.size_inch or r.size_inferred
        screen = "・".join(x for x in [f'{size:g}"' if size else "", s.panel_tech or "",
                                       f"{s.res_w}×{s.res_h}" if s.res_w and s.res_h else "",
                                       f"{s.refresh_hz:g}Hz" if s.refresh_hz else ""] if x)
        name = " ".join(x for x in [s.brand or "", s.model or ""] if x) or "（無機型名）"
        out.append(f"- {name}｜{screen or '螢幕規格未寫'}｜可信度 {r.confidence.value}")
    return "\n".join(out + ["", DRAFT_NOTE]) + "\n"
