"""人工更正：config.yaml 的 corrections 清單，最高優先，網路資料不能覆蓋。

每次蒐集與每次產生週報前都會套用（重複套用不會重複產生更新事件）。
- 數值有實際改變時產生 updated 事件（tag="manual"），週報「規格更新」會列出來確認已生效
- 設成 null（空白）＝確認這個數值是錯的，保持空白，之後的新聞也不能再填
- 找不到對應機型的更正，健康檢查會提醒
"""

from __future__ import annotations

from functools import lru_cache

import logging

from .db import DB, utcnow
from .panel_decode import canonical_maker
from .xlsx_safe import excel_safe
from .schema import Confidence, FieldSource, PanelEvent, PanelRecord, PanelSpec

log = logging.getLogger(__name__)

IDENTITY = {"brand", "model"}


def items(cfg: dict) -> list[dict]:
    """全部人工更正：config.yaml 的 corrections ＋ corrections 資料夾裡的 Excel／CSV。"""
    out = [c for c in (cfg.get("corrections") or []) if isinstance(c, dict) and c.get("brand") and c.get("model")]
    return out + load_files(cfg)[0]


def _label(c: dict) -> str:
    extra = "、".join(f"{k}={v}" for k, v in (c.get("match") or {}).items())
    where = f"［{c['_origin']}］" if c.get("_origin") else ""
    return f"{where}{c['brand']} {c['model']}" + (f"（{extra}）" if extra else "")


# ---------- Excel／CSV 更正檔（corrections 資料夾）----------
# 表頭（括號內是說明，比對時忽略）→ 欄位。品牌、機型必填；空白＝不更動；填「清空」＝確認錯誤、保持空白
SHEET_COLUMNS = [
    ("品牌", "brand"), ("機型", "model"), ("比對尺寸（吋，選填）", "match_size"), ("比對解析度（選填，例 2560x1600）", "match_res"),
    ("面板廠", "panel_maker"), ("面板型號", "panel_model"), ("面板技術", "panel_tech"), ("尺寸（吋）", "size_inch"),
    ("解析度（例 2560x1600）", "res"), ("刷新率（Hz）", "refresh_hz"), ("反應時間（ms）", "response_ms"),
    ("SDR 亮度（nits）", "sdr_nits"), ("HDR 峰值（nits）", "hdr_peak_nits"), ("DCI-P3（%）", "dci_p3_pct"),
    ("sRGB（%）", "srgb_pct"), ("Adobe RGB（%）", "adobe_rgb_pct"), ("NTSC（%）", "ntsc_pct"), ("表面處理", "surface"),
    ("觸控（是／否）", "touch"), ("背板", "backplane"), ("色深", "color_depth_desc"), ("調光", "dimming"),
    ("PWM（Hz）", "pwm_hz"), ("起價", "price"), ("幣別（USD、TWD…）", "price_currency"),
    ("排除（是＝不列入報告）", "exclude"), ("來源說明", "note"),
]
_TRUE = {"是", "有", "支援", "y", "yes", "true", "✓", "v", "1"}
_FALSE = {"否", "無", "不支援", "n", "no", "false", "✗", "x", "0"}


def _head_key(h) -> str:
    import re
    return re.sub(r"[（(].*?[）)]|\s", "", str(h or "")).lower()


_HEAD_MAP = {_head_key(h): f for h, f in SHEET_COLUMNS}


def _res(v) -> tuple[int, int] | None:
    import re
    m = re.fullmatch(r"\s*(\d{3,4})\s*[x×*X]\s*(\d{3,4})\s*", str(v))
    return (int(m.group(1)), int(m.group(2))) if m else None


def _rows_from_file(path) -> list[list]:
    if path.suffix.lower() == ".csv":
        import csv
        for enc in ("utf-8-sig", "big5", "cp950"):
            try:
                with open(path, encoding=enc, newline="") as f:
                    return [r for r in csv.reader(f)]
            except UnicodeDecodeError:
                continue
        return []
    import openpyxl
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    ws = wb["人工更正"] if "人工更正" in wb.sheetnames else wb.worksheets[0]
    return [list(r) for r in ws.iter_rows(values_only=True)]


def parse_rows(rows: list[list], origin: str) -> tuple[list[dict], list[str]]:
    """把表格轉成更正項目。回傳（項目, 錯誤說明）。"""
    out, errors = [], []
    head_i = next((i for i, r in enumerate(rows[:20]) if {"品牌", "機型"} <= {_head_key(c) for c in r}), None)
    if head_i is None:
        return [], [f"［{origin}］找不到「品牌」「機型」表頭"]
    fields = [_HEAD_MAP.get(_head_key(c)) for c in rows[head_i]]
    unknown = [str(c) for c, f in zip(rows[head_i], fields) if c not in (None, "") and not f]
    if unknown:
        errors.append(f"［{origin}］看不懂的欄位（已略過）：{'、'.join(unknown)}")
    for n, row in enumerate(rows[head_i + 1:], start=head_i + 2):
        vals = {f: (str(v).strip() if v is not None else "") for f, v in zip(fields, row) if f}
        if not vals.get("brand") or not vals.get("model"):
            continue
        item = {"brand": vals["brand"], "model": vals["model"], "set": {}, "match": {}, "_origin": f"{origin} 第 {n} 列",
                "note": vals.get("note") or f"人工更正檔 {origin}"}
        if vals.get("match_size"):
            item["match"]["size_inch"] = vals["match_size"]
        if vals.get("match_res"):
            r = _res(vals["match_res"])
            if r:
                item["match"].update({"res_w": r[0], "res_h": r[1]})
            else:
                errors.append(f"［{item['_origin']}］比對解析度格式不對：{vals['match_res']}（例 2560x1600）")
        for f, v in vals.items():
            if f in ("brand", "model", "note", "match_size", "match_res") or v == "":
                continue
            if f == "exclude":
                if v.lower() in _TRUE:
                    item["exclude"] = True
                continue
            if v in ("清空", "刪除", "null"):
                if f == "res":
                    item["set"].update({"res_w": None, "res_h": None})
                else:
                    item["set"][f] = None
            elif f == "res":
                r = _res(v)
                if r:
                    item["set"].update({"res_w": r[0], "res_h": r[1]})
                else:
                    errors.append(f"［{item['_origin']}］解析度格式不對：{v}（例 2560x1600）")
            elif f == "touch":
                low = v.lower()
                if low in _TRUE or low in _FALSE:
                    item["set"]["touch"] = low in _TRUE
                else:
                    errors.append(f"［{item['_origin']}］觸控請填「是」或「否」：{v}")
            else:
                item["set"][f] = v
        if item["set"] or item.get("exclude"):
            out.append(item)
    return out, errors


def corrections_dir(cfg: dict):
    from .config import ROOT
    from pathlib import Path
    d = Path(cfg.get("corrections_dir") or "corrections")
    return d if d.is_absolute() else ROOT / d


def load_files(cfg: dict) -> tuple[list[dict], list[str]]:
    """讀取 corrections 資料夾裡所有 .xlsx／.csv（檔名開頭是 ~$ 的 Excel 暫存檔略過）。"""
    d = corrections_dir(cfg)
    if not d.is_dir():
        return [], []
    out, errors = [], []
    for path in sorted(d.iterdir()):
        if path.suffix.lower() not in (".xlsx", ".csv") or path.name.startswith(("~$", ".")):
            continue
        try:
            items_, errs = parse_rows(_rows_from_file(path), path.name)
        except Exception as exc:
            items_, errs = [], [f"［{path.name}］無法讀取：{type(exc).__name__}"]
        out += items_
        errors += errs
    return out, errors


def write_template(ws, rows: list[dict] | None = None):
    """在工作表寫入人工更正範本：說明列＋表頭＋（可選）預先填好品牌、機型、比對尺寸與解析度的列。"""
    from openpyxl.comments import Comment
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    from openpyxl.worksheet.datavalidation import DataValidation
    ws.title = "人工更正"
    n = len(SHEET_COLUMNS)
    ws.cell(row=1, column=1, value="人工更正：把確認過的規格填在這裡，存檔後「直接回覆週報 email、附上這個檔案」就好"
                                   "（也可以上傳到 GitHub 的 corrections 資料夾）。下次蒐集會套用，並回信告訴你收到幾列、有沒有格式錯誤。").font = Font(bold=True, size=12)
    ws.cell(row=2, column=1, value="規則：品牌、機型必填；空白＝不更動；填「清空」＝確認原本的數值是錯的、保持空白；"
                                   "比對尺寸／解析度可指定只改某個螢幕選配（已預先填好）。滑鼠移到空白格上，"
                                   "紅色小三角的註解會顯示目前的數值與出處，只要改錯的那格。").font = Font(color="666666")
    for c in (1, 2):
        ws.merge_cells(start_row=c, start_column=1, end_row=c, end_column=n)
        ws.cell(row=c, column=1).alignment = Alignment(wrap_text=True, vertical="center")
        ws.row_dimensions[c].height = 36
    head_fill, key_fill = PatternFill("solid", fgColor="1F3A5F"), PatternFill("solid", fgColor="EEF2F7")
    for j, (h, f) in enumerate(SHEET_COLUMNS, 1):
        c = ws.cell(row=3, column=j, value=h)
        c.font, c.fill = Font(bold=True, color="FFFFFF"), head_fill
        c.alignment = Alignment(wrap_text=True, vertical="center", horizontal="center")
        ws.column_dimensions[get_column_letter(j)].width = 18 if f in ("model", "note", "panel_model") else 12
    ws.row_dimensions[3].height = 34
    ws.freeze_panes = "C4"
    for i, r in enumerate(rows or [], start=4):
        for j, (_, f) in enumerate(SHEET_COLUMNS, 1):
            if f in r and r[f] not in (None, ""):
                ws.cell(row=i, column=j, value=excel_safe(r[f]))
            if f in ("brand", "model", "match_size", "match_res"):
                ws.cell(row=i, column=j).fill = key_fill
            elif f in (r.get("_current") or {}) and r.get(f) in (None, ""):
                cm = Comment(r["_current"][f], "display-intel")
                cm.width, cm.height = 260, 70
                ws.cell(row=i, column=j).comment = cm
    last = max(4 + len(rows or []) + 50, 60)
    col = {f: get_column_letter(j) for j, (_, f) in enumerate(SHEET_COLUMNS, 1)}
    for f, options in (("touch", "是,否,清空"), ("exclude", "是"), ("panel_tech", "IPS LCD,VA LCD,Mini LED LCD,OLED,Tandem OLED,清空"),
                       ("surface", "AG,AGLR,AR,BV,BV+AR,清空")):
        dv = DataValidation(type="list", formula1=f'"{options}"', allow_blank=True, showErrorMessage=False)
        ws.add_data_validation(dv)
        dv.add(f"{col[f]}4:{col[f]}{last}")
    return ws


@lru_cache(maxsize=4096)
def _norm_identity(brand: str, model: str) -> tuple[str, str]:
    """DI-091 補修：更正寫的品牌／機型，用和紀錄一樣的規則整理（Lenovo ThinkPad＋X1 Carbon → Lenovo＋ThinkPad X1 Carbon）。"""
    try:
        from .extract import normalize_identity
        n = normalize_identity(PanelSpec(brand=brand or None, model=model or None))
        return (n.brand or "").strip(), (n.model or "").strip()
    except Exception:  # 整理失敗就照原字串比
        return brand.strip(), model.strip()


def _same_identity(s: PanelSpec, brand: str, model: str) -> bool:
    from .verify import model_norm
    return ((s.brand or "").strip().lower() == brand.strip().lower()
            and model_norm(s) == model_norm(PanelSpec(brand=brand, model=model)))


def matches(c: dict, rec: PanelRecord) -> bool:
    s = rec.spec
    cb, cm = str(c["brand"]), str(c["model"])
    # 先照原字串比（舊行為）；對不到再把更正的品牌／機型用同一套規則整理後比，品牌欄寫系列名的舊更正拆分後仍對得到
    if not _same_identity(s, cb, cm) and not _same_identity(s, *_norm_identity(cb, cm)):
        return False
    note = str(c.get("note") or "").strip()
    sets = c.get("set") or {}
    # 這筆更正要寫的欄位，紀錄裡已經全部是那些值（更正套用過，之後又被合併、重建）：比對欄位改過也算對到
    done = bool(sets) and all(_same(getattr(s, f, None), v) for f, v in sets.items())
    for k, v in (c.get("match") or {}).items():
        cur = getattr(s, k, None)
        if cur is not None and (str(cur).lower() == str(v).lower() or (isinstance(cur, (int, float)) and _num(v) == cur)):
            continue
        # 這筆更正自己改了比對欄位（例如比對 13 吋、改成 13.6 吋）：套用過後，只要那個欄位是這筆更正寫的就算對到，
        # 不然下次就會被當成「找不到機型」（12/20 週報健康檢查 6 筆誤報）
        fs = rec.field_sources.get(k)
        if k in sets and (done or (fs is not None and fs.kind == "manual" and fs.source == note)):
            continue
        return False
    return True


def _same(cur, v) -> bool:
    if cur is None or v is None:
        return cur is None and v is None
    if isinstance(cur, (int, float)) and not isinstance(cur, bool):
        return _num(v) == float(cur)
    return str(cur).strip().lower() == str(v).strip().lower()


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def validate(c: dict) -> tuple[dict, list[str]]:
    """檢查欄位名稱與型別；回傳（可套用的值, 錯誤說明）。"""
    errors, values = [], {}
    if c.get("exclude"):
        return {}, []
    for f, v in (c.get("set") or {}).items():
        if f not in PanelSpec.model_fields or f in IDENTITY or f == "evidence":
            errors.append(f"{_label(c)}：沒有「{f}」這個欄位")
            continue
        if v is None:
            values[f] = None
            continue
        try:
            values[f] = getattr(PanelSpec(**{f: v}), f)
        except Exception:
            errors.append(f"{_label(c)}：{f} 的值「{v}」格式不對")
            continue
        if f == "panel_maker":
            values[f] = canonical_maker(values[f]) or values[f]
    return values, errors


def apply(db: DB, cfg: dict) -> dict:
    """套用全部人工更正。回傳統計（matched / changed / unmatched / errors）。"""
    from .verify import _derived
    stats = {"items": 0, "matched": 0, "changed": 0, "excluded": 0, "unmatched": [], "errors": []}
    corr = items(cfg)
    records = db.all_panels()
    # 排除來源：這些網頁（例如多年前的舊文、舊特價文）帶進來的機型不列入報告
    for pat in cfg.get("exclude_sources") or []:
        for rec in records:
            doms = {fs.domain for fs in rec.field_sources.values() if fs.kind == "article"}
            if str(pat) in rec.source_url and len(doms) <= 1 and rec.confidence != Confidence.E:
                _exclude(rec, f"來源已排除：{pat}")
                db.put_panel(rec)
                stats["excluded"] += 1
    if not corr:
        return stats
    now = utcnow()
    for c in corr:
        stats["items"] += 1
        values, errors = validate(c)
        stats["errors"] += errors
        targets = [r for r in records if matches(c, r)]
        if not targets:
            stats["unmatched"].append(_label(c))
            continue
        note = str(c.get("note") or "").strip()
        if c.get("exclude"):
            for rec in targets:
                stats["matched"] += 1
                if rec.confidence != Confidence.E:
                    _exclude(rec, "人工排除" + (f"：{note}" if note else ""))
                    db.put_panel(rec)
                    stats["excluded"] += 1
            continue
        for rec in targets:
            stats["matched"] += 1
            data = rec.spec.model_dump()
            changes, touched = {}, False
            for f, v in values.items():
                if data.get(f) != v:
                    changes[f] = [data.get(f), v]
                    data[f] = v
                fs = rec.field_sources.get(f)
                if fs is None or fs.kind != "manual" or fs.source != note or f in changes:
                    touched = True
                    rec.field_sources[f] = FieldSource(source=note, conf=Confidence.A, at=now, kind="manual")
                    rec.corroborated.pop(f, None)
                    if v is None:
                        data["evidence"].pop(f, None)
                    else:
                        data["evidence"][f] = "人工更正" + (f"：{note}" if note else "")
            if not touched:
                continue  # 已套用過，什麼都不用做
            rec.spec = PanelSpec(**data)
            if changes:
                rec.last_updated = now
                rec.flags = [fl for fl in rec.flags if not any(f"：{f}（" in fl for f in changes)]  # 已人工裁決的不一致不再列
            rec = _derived(rec)
            db.put_panel(rec)
            if changes:
                stats["changed"] += 1
                ev = PanelEvent(kind="updated", record=rec, changes=changes)
                payload = ev.model_dump(mode="json") | {"tag": "manual"}
                db.add_event("panel", "updated", payload, Confidence.A.value, "", "人工更正" + (f"：{note}" if note else ""))
    if stats["changed"] or stats["unmatched"] or stats["errors"]:
        log.info("人工更正：%d 項，套用到 %d 筆，改變 %d 筆；找不到 %s；錯誤 %s", stats["items"], stats["matched"],
                 stats["changed"], stats["unmatched"] or "無", stats["errors"] or "無")
    return stats


def _exclude(rec: PanelRecord, why: str):
    """改成待確認（E）：不列入報告，資料保留；原可信度記在 flags，方便恢復。"""
    rec.flags.append(f"{why}（原可信度 {rec.confidence.value}，改為待確認、不列入報告）")
    rec.confidence = Confidence.E


def unmatched(records: list[PanelRecord], cfg: dict) -> tuple[list[str], list[str]]:
    """健康檢查用：找不到機型的更正、格式錯誤。"""
    miss, errs = [], list(load_files(cfg)[1])
    for c in items(cfg):
        errs += validate(c)[1]
        if not any(matches(c, r) for r in records):
            miss.append(_label(c))
    return miss, errs


# ---------------------------------------------------------------- Batch 2B：更正預覽（I50）與類似機型提示（I97）
# 兩者都只「算」不「寫」：不動資料庫、不寫更正檔，也不改傳進來的紀錄。

def simulate(rec: PanelRecord, item: dict) -> tuple[PanelRecord, dict, list[str]]:
    """I50：在紀錄的複本上試套一筆更正（和 apply 同樣的寫值規則），回傳（套用後的複本, 變動 {欄位: [原值, 新值]}, 錯誤）。"""
    from .verify import _derived
    values, errors = validate(item)
    after = rec.model_copy(deep=True)
    if item.get("exclude"):
        return after, {}, errors
    data = after.spec.model_dump()
    changes = {}
    for f, v in values.items():
        if data.get(f) != v:
            changes[f] = [data.get(f), v]
            data[f] = v
    if changes:
        after.spec = PanelSpec(**data)
        after = _derived(after)
    return after, changes, errors


SIMILAR_NUM_PCT = 0.05  # I97：數值欄位原值差 5% 以內算「相近」


def _series(model: str) -> str:
    """機型的系列：第一個字（Zenbook 14 → zenbook）。太短（≤2 字）不算系列。"""
    import re
    w = re.split(r"[\s\-_]+", str(model or "").strip().lower())
    return w[0] if w and len(w[0]) > 2 else ""


def _close(cur, old) -> str:
    """I97：候選機型目前的值和被更正前的原值比 → 「相同」「相近（差 x%）」或空字串。"""
    if cur is None or old is None:
        return ""
    if _same(cur, old):
        return "相同"
    a, b = _num(cur), _num(old)
    if a is not None and b is not None and not isinstance(cur, bool) and b and abs(a - b) / abs(b) <= SIMILAR_NUM_PCT:
        return f"相近（差 {abs(a - b) / abs(b) * 100:.1f}%）"
    return ""


def rule_hints(rules: list[dict], records: list[PanelRecord], limit: int = 100) -> list[dict]:
    """I97：已更正過的規則（某機型某欄位 原值 → 新值）→ 提示其他類似機型也檢查同一欄位。只提示、不套用。

    rules：[{"key", "field", "old", "new", "old_known"}]。候選機型要：不是 E、不是同品牌同機型、這個欄位不是人工更正過、
    目前值不等於新值；而且（同品牌 或 同面板料號），並符合下列之一：
    - 這個欄位目前值和原值相同或相近（數值差 5% 內）；
    - 原值不明時，要同面板料號或同系列才提示。
    """
    by_key = {r.key: r for r in records}
    out, seen = [], set()
    for rule in rules:
        src = by_key.get(rule.get("key", ""))
        f = rule.get("field", "")
        if src is None or f not in PanelSpec.model_fields or f in IDENTITY:
            continue
        ss = src.spec
        sb, sm, spm = (ss.brand or "").strip().lower(), (ss.model or "").strip().lower(), (ss.panel_model or "").strip().lower()
        ser = _series(ss.model)
        for c in records:
            if c.key == src.key or c.confidence == Confidence.E:
                continue
            cs = c.spec
            cb, cm = (cs.brand or "").strip().lower(), (cs.model or "").strip().lower()
            if (cb, cm) == (sb, sm):
                continue
            fs = c.field_sources.get(f)
            if fs is not None and fs.kind == "manual":
                continue  # 這款這個欄位已經人工確認過
            cur = getattr(cs, f, None)
            if _same(cur, rule.get("new")):
                continue  # 已經是更正後的值
            why = []
            same_brand = bool(cb) and cb == sb
            same_pm = bool(spm) and spm == (cs.panel_model or "").strip().lower()
            same_series = same_brand and bool(ser) and ser == _series(cs.model)
            if not (same_brand or same_pm):
                continue
            if same_brand:
                why.append("同品牌")
            if same_series:
                why.append(f"同系列（{ser}）")
            if same_pm:
                why.append(f"同面板料號（{cs.panel_model}）")
            if rule.get("old_known", True):
                close = _close(cur, rule.get("old"))
                if not close:
                    continue
                why.append(f"同欄位原值{close}")
            elif not (same_pm or same_series):
                continue
            else:
                why.append("原值不明（只依料號／系列）")
            k = (c.key, f)
            if k in seen:
                continue
            seen.add(k)
            out.append({"key": c.key, "label": f"{cs.brand or ''} {cs.model or ''}".strip(), "field": f, "cur": cur,
                        "from_key": src.key, "from_label": f"{ss.brand or ''} {ss.model or ''}".strip(),
                        "old": rule.get("old"), "new": rule.get("new"), "old_known": rule.get("old_known", True),
                        "why": why, "score": (0 if same_pm else 1) + (0 if same_series else 1)})
    # DI-110（12-29）：原值相同或相近的排前面（值得看），原值不明、只靠料號／系列的排後面（網頁收在「其他可能」）
    out.sort(key=lambda h: (not h["old_known"], h["score"], h["label"].lower(), h["field"]))
    return out[:limit]
