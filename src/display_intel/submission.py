"""面板資料開放填報（網頁版 1.17.0，SPEC-display-intel-open-submission-schema-2026-12-27）。

所有表單、列表、篩選器、CSV／JSON 匯出都讀同一份 config/submission_schema.json（schema_config）：
欄位或模組的 enabled 改成 false，四處一起隱藏；關閉的模組既有資料保留不刪。

規則：
- 零腦補：沒填的數字、日期、下拉存 None，文字存 ""；不從其他欄位推算。
- 新填報與匯入一律 pending；前端或匯入檔帶來的 status 一律忽略；只有審核（review）能改成 approved／rejected。
- 匯入預設 dry-run；型別或選項錯誤的那筆不寫入；重複鍵（panel_maker＋case_alias）預設跳過並列出；
  不認得的欄位移到 extra_attributes。
- 資料只存 NAS web-state/submissions.json（不進 git、資料庫或雲端），每次寫入前備份，留 20 份。
- ground_truth_eval（模型閉環）只給審核者：預測快照寫下後不覆寫，要改預測就新增一筆快照（舊的移到 history）。
"""
from __future__ import annotations

import copy
import csv
import io
import json
import os
import re
import secrets
import shutil
import threading
import unicodedata
from datetime import date, datetime, timezone
from pathlib import Path

from .config import ROOT

SCHEMA_PATH = ROOT / "config" / "submission_schema.json"
KEEP_BACKUPS = 20
MAX_RECORDS = 5000
MAX_TEXT = 1000
MAX_IMPORT = 1000
EVAL = "ground_truth_eval"
PRED_FIELDS = ("prediction_snapshot_at", "predicted_mp_quarter", "predicted_tech_judgment",
               "prediction_basis", "prediction_confidence")
FORMULA_START = ("=", "+", "-", "@", "\t", "\r")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_QUARTER = re.compile(r"^(\d{4})\s*Q([1-4])$", re.I)


def load_schema(path: Path | None = None) -> dict:
    return json.loads(Path(path or SCHEMA_PATH).read_text(encoding="utf-8"))


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


# ---------------------------------------------------------------- 欄位清單（全部從 schema 來）

def _default(fd: dict):
    return copy.deepcopy(fd.get("default"))


def core_fields(schema: dict, include_system: bool = True) -> list[dict]:
    c = schema.get("core") or {}
    if not c.get("enabled", True):
        return []
    return [fd for fd in c.get("fields", []) if fd.get("enabled", True) and (include_system or not fd.get("system"))]


def modules(schema: dict, reviewer: bool = True, enabled_only: bool = True) -> list[tuple[str, dict]]:
    out = []
    for key, m in (schema.get("modules") or {}).items():
        if enabled_only and not m.get("enabled", True):
            continue
        if not reviewer and m.get("visibility") == "reviewer_only":
            continue
        out.append((key, m))
    return out


def module_fields(m: dict) -> list[dict]:
    return [fd for fd in m.get("fields", []) if fd.get("enabled", True)]


def all_keys(schema: dict) -> set[str]:
    keys = set()
    for fd in (schema.get("core") or {}).get("fields", []):
        keys.add(fd["key"])
        keys.update(s["key"] for s in fd.get("fields", []))
    for _, m in modules(schema, enabled_only=False):
        keys.update(fd["key"] for fd in m.get("fields", []))
    return keys


def extra_enabled(schema: dict) -> bool:
    return bool((schema.get("extra_attributes") or {}).get("enabled", True))


def columns(schema: dict, reviewer: bool = False) -> list[tuple[str, str, dict]]:
    """匯出、列表用的欄位：(路徑, 標題, 欄位設定)；只含 enabled 的，順序照設定檔。"""
    cols = []
    for fd in core_fields(schema):
        if fd["key"] == "record_id":
            continue
        if fd["type"] == "object":
            cols += [(f"core.{fd['key']}.{s['key']}", f"{fd['label']}・{s['label']}", s)
                     for s in fd.get("fields", []) if s.get("enabled", True)]
        else:
            cols.append((f"core.{fd['key']}", fd["label"], fd))
    for mk, m in modules(schema, reviewer=reviewer):
        cols += [(f"modules.{mk}.{fd['key']}", f"{m['label']}・{fd['label']}", fd) for fd in module_fields(m)]
    return cols


def get_path(rec: dict, path: str):
    cur = rec
    for p in path.split("."):
        if not isinstance(cur, dict):
            return None
        cur = cur.get(p)
    return cur


# ---------------------------------------------------------------- 驗證（零腦補）

def _check(fd: dict, v, where: str, errors: list[str]):
    """回傳清理後的值；錯了寫進 errors。沒提供的值 → 欄位預設（None 或 ""），不推測。"""
    t = fd["type"]
    if v is None or (isinstance(v, str) and not v.strip() and t not in ("string",)):
        return _default(fd) if t != "object" else None
    if t == "string":
        if not isinstance(v, str):
            errors.append(f"{where}：要是文字"); return ""
        return v.strip()[:MAX_TEXT]
    if t == "url":
        if not isinstance(v, str) or not re.match(r"^https?://[^\s<>\"']+$", v.strip()):
            errors.append(f"{where}：網址要是 http(s)://"); return ""
        return v.strip()[:MAX_TEXT]
    if t == "number":
        if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v or v in (float("inf"), float("-inf")):
            errors.append(f"{where}：要是數字"); return None
        if "min" in fd and v < fd["min"]:
            errors.append(f"{where}：不可小於 {fd['min']}"); return None
        return v
    if t == "select":
        if not isinstance(v, str):
            errors.append(f"{where}：要從選項裡選"); return None
        v = v.strip()
        if v not in fd.get("options", []) and not (fd.get("allow_custom") and 0 < len(v) <= 80):
            errors.append(f"{where}：「{v[:40]}」不是選項"); return None
        return v
    if t == "multi_select":
        if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
            errors.append(f"{where}：要是選項清單"); return None
        out = []
        for x in (x.strip() for x in v):
            if x and x not in out:
                if x not in fd.get("options", []) and not (fd.get("allow_custom") and len(x) <= 80):
                    errors.append(f"{where}：「{x[:40]}」不是選項")
                out.append(x)
        return out or None
    if t == "date":
        if not isinstance(v, str) or not _DATE.match(v.strip()):
            errors.append(f"{where}：日期格式要是 YYYY-MM-DD"); return None
        try:
            date.fromisoformat(v.strip())
        except ValueError:
            errors.append(f"{where}：日期不存在"); return None
        return v.strip()
    if t == "datetime":
        try:
            return datetime.fromisoformat(str(v).strip()).isoformat()
        except ValueError:
            errors.append(f"{where}：時間格式不對"); return None
    return _default(fd)


def _extra(schema: dict, raw, errors: list[str]) -> dict:
    ex = schema.get("extra_attributes") or {}
    if raw in (None, {}):
        return {}
    if not isinstance(raw, dict):
        errors.append("自訂欄位要是 key／value"); return {}
    pat = re.compile(ex.get("key_pattern") or r"^[A-Za-z0-9_\-\u4e00-\u9fff]{1,64}$")
    taken = all_keys(schema)
    if len(raw) > int(ex.get("max_items", 30)):
        errors.append(f"自訂欄位最多 {ex.get('max_items', 30)} 組（這筆有 {len(raw)} 組）")
        return {}
    out = {}
    for k, v in raw.items():
        k2 = str(k).strip()
        if not pat.match(k2):
            errors.append(f"自訂欄位「{k2[:40]}」：key 只能用英數字、底線、連字號、中文，1～64 字"); continue
        if k2 in taken:
            errors.append(f"自訂欄位「{k2}」和正式欄位同名"); continue
        if k2 in out:
            errors.append(f"自訂欄位「{k2}」重複"); continue
        if v is not None and not isinstance(v, (str, int, float, bool)):
            errors.append(f"自訂欄位「{k2}」：值只能是文字、數字、是非或空白"); continue
        out[k2] = v.strip()[:MAX_TEXT] if isinstance(v, str) else v
    return out


def normalize(raw, schema: dict, old: dict | None = None) -> tuple[dict, list[str], list[str]]:
    """一筆原始填報 → (乾淨紀錄, 錯誤, 移到自訂欄位的 key)。

    raw 可以是巢狀（core／modules／extra_attributes），也可以把欄位攤平放在最外層。
    status 與系統欄一律忽略。關閉的模組：有值照原樣保留（不顯示）。"""
    errors, moved = [], []
    if not isinstance(raw, dict):
        return {}, ["這筆不是物件"], []
    flat = {k: v for k, v in raw.items() if k not in ("core", "modules", "extra_attributes", "_example_note")}
    core_in = dict(raw.get("core") or {}) if isinstance(raw.get("core"), dict) else {}
    mods_in = raw.get("modules") if isinstance(raw.get("modules"), dict) else {}
    rec = {"record_id": (old or {}).get("record_id"), "core": {}, "modules": {}, "extra_attributes": {}}
    core_all = (schema.get("core") or {}).get("fields", [])
    known_core = {fd["key"] for fd in core_all}
    for fd in core_all:
        k = fd["key"]
        if fd.get("system"):
            rec["core"][k] = copy.deepcopy((old or {}).get("core", {}).get(k, _default(fd)))
            continue
        v = core_in.pop(k, flat.pop(k, None))
        if fd["type"] == "object":
            sub = v if isinstance(v, dict) else {}
            if v is not None and not isinstance(v, dict):
                errors.append(f"{fd['label']}：要是物件")
            rec["core"][k] = {s["key"]: _check(s, sub.get(s["key"]), f"{fd['label']}・{s['label']}", errors)
                              for s in fd.get("fields", [])}
            continue
        rec["core"][k] = _check(fd, v, fd["label"], errors)
    for k in ("status", "record_id"):
        core_in.pop(k, None); flat.pop(k, None)
    for mk, m in modules(schema, enabled_only=False):
        src = mods_in.get(mk) if isinstance(mods_in.get(mk), dict) else {}
        src = dict(src)
        for fd in m.get("fields", []):
            if fd["key"] in flat and fd["key"] not in src:
                src[fd["key"]] = flat.pop(fd["key"])
        if not m.get("enabled", True):
            prev = (old or {}).get("modules", {}).get(mk)
            if src or prev:
                rec["modules"][mk] = src if src else prev  # 關閉的模組：原值保留，不檢查、不顯示
            continue
        rec["modules"][mk] = {fd["key"]: _check(fd, src.pop(fd["key"], None), f"{m['label']}・{fd['label']}", errors)
                              for fd in m.get("fields", [])}
        for k, v in src.items():
            flat.setdefault(k, v)
    extra_in = raw.get("extra_attributes") if isinstance(raw.get("extra_attributes"), dict) else {}
    extra_in = dict(extra_in)
    for k, v in list(core_in.items()) + list(flat.items()):
        if k in known_core or k.startswith("_"):
            continue
        if k not in extra_in:
            moved.append(k)
            extra_in[k] = v if (v is None or isinstance(v, (str, int, float, bool))) else json.dumps(v, ensure_ascii=False)
    rec["extra_attributes"] = _extra(schema, extra_in, errors) if extra_enabled(schema) or extra_in else {}
    for fd in core_all:
        if fd.get("required") and not fd.get("system") and fd.get("enabled", True) and rec["core"].get(fd["key"]) in (None, ""):
            errors.append(f"{fd['label']}：必填")
    if rec["core"].get("panel_maker") == "Other" and not rec["core"].get("panel_maker_other"):
        errors.append("面板廠選 Other 時要寫是哪一家")
    rec["core"]["status"] = (old or {}).get("core", {}).get("status") or "pending"
    return rec, errors, moved


_DUP_PUNCT = re.compile(r"[\s\-_.·・/\\()\[\]{}「」『』【】,，、:：;；'\"‐‑–—]+")


def dup_key(rec: dict, schema: dict) -> tuple:
    parts = []
    for k in schema.get("duplicate_key") or ["panel_maker", "case_alias"]:
        v = (rec.get("core") or {}).get(k)
        if k == "panel_maker" and v == "Other":
            v = "Other:" + str((rec.get("core") or {}).get("panel_maker_other") or "")
        # DI-075：全形半形、相容字（Ａ／A、１／1）視為同一個
        # DI-075（12-29）：空白、連字號、底線、點、斜線、括號也不算差別（「Fake-Case A」＝「fake case a」＝「FakeCaseA」）
        parts.append(_DUP_PUNCT.sub("", unicodedata.normalize("NFKC", str(v or ""))).casefold())
    return tuple(parts)


# ---------------------------------------------------------------- 存放（只在 NAS web-state）

class Store:
    def __init__(self, root: Path, schema_path: Path | None = None):
        self.path = Path(root) / "submissions.json"
        self.backups = Path(root) / "submissions-backup"
        self.schema_path = schema_path
        self.lock = threading.RLock()

    @property
    def schema(self) -> dict:
        return load_schema(self.schema_path)

    def records(self) -> list[dict]:
        with self.lock:
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return []
            return [r for r in (data.get("records") if isinstance(data, dict) else []) or []
                    if isinstance(r, dict) and r.get("record_id")]

    def get(self, rid: str) -> dict | None:
        return next((r for r in self.records() if r["record_id"] == rid), None)

    def _write(self, recs: list[dict]):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.exists():
            self.backups.mkdir(exist_ok=True)
            os.chmod(self.backups, 0o700)
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%f")
            dst = self.backups / f"submissions-{stamp}.json"
            shutil.copyfile(self.path, dst)
            os.chmod(dst, 0o600)
            for old in sorted(self.backups.glob("submissions-*.json"))[:-KEEP_BACKUPS]:
                old.unlink()
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps({"version": 1, "records": recs}, ensure_ascii=False, indent=1), encoding="utf-8")
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.path)

    def _new_id(self, recs) -> str:
        have = {r["record_id"] for r in recs}
        while True:
            rid = "s" + secrets.token_hex(5)
            if rid not in have:
                return rid

    def save(self, raw: dict) -> tuple[dict | None, list[str]]:
        """新增或修改一筆。status 一律不從請求來：新的是 pending；改內容會退回 pending 重新審核。"""
        schema = self.schema
        with self.lock:
            recs = self.records()
            rid = str((raw or {}).get("record_id") or "")
            old = next((r for r in recs if r["record_id"] == rid), None) if rid else None
            if rid and old is None:
                return None, ["找不到這筆資料"]
            rec, errors, _ = normalize(raw, schema, old)
            if old is not None and EVAL in old.get("modules", {}):
                rec["modules"][EVAL] = old["modules"][EVAL]  # 預測與對答案只走 eval API
                rec.setdefault("eval_history", old.get("eval_history", []))
            elif EVAL in rec["modules"]:
                errors += _first_snapshot(rec["modules"][EVAL])
            dk = dup_key(rec, schema)
            if any(dup_key(r, schema) == dk and r["record_id"] != rid for r in recs):
                errors.append("已經有同面板廠、同案名的資料")
            if old is None and len(recs) >= MAX_RECORDS:
                errors.append(f"最多 {MAX_RECORDS} 筆")
            if errors:
                return None, errors
            t = now_iso()
            rec["record_id"] = rid or self._new_id(recs)
            rec["core"].update(status="pending", updated_at=t, reviewed_by="", reviewed_at=None, review_note="",
                               created_at=(old or {}).get("core", {}).get("created_at") or t)
            if old is not None and old.get("core", {}).get("status") != "pending":
                rec["core"]["review_note"] = "內容改過，重新審核"
            recs = [rec if r["record_id"] == rec["record_id"] else r for r in recs] if old else recs + [rec]
            self._write(recs)
            return rec, []

    def review(self, rid: str, status: str, reviewer: str, note: str = "") -> dict:
        if status not in ("approved", "rejected", "pending"):
            raise ValueError("審核結果只能是 approved、rejected 或 pending")
        with self.lock:
            recs = self.records()
            r = next((x for x in recs if x["record_id"] == rid), None)
            if r is None:
                raise ValueError("找不到這筆資料")
            t = now_iso()
            r["core"].update(status=status, reviewed_by=str(reviewer)[:60], reviewed_at=t,
                             review_note=str(note or "").strip()[:MAX_TEXT], updated_at=t)
            self._write(recs)
            return r

    def update_eval(self, rid: str, data: dict, new_snapshot: bool = False) -> tuple[dict | None, list[str]]:
        """回填實際結果、或新增一筆預測快照。已寫下的預測不可覆寫。"""
        schema = self.schema
        m = dict(modules(schema)).get(EVAL)
        if not m:
            return None, ["模型閉環模組沒有開"]
        with self.lock:
            recs = self.records()
            r = next((x for x in recs if x["record_id"] == rid), None)
            if r is None:
                return None, ["找不到這筆資料"]
            cur = dict(r.get("modules", {}).get(EVAL) or {fd["key"]: _default(fd) for fd in m["fields"]})
            errors = []
            clean = {fd["key"]: _check(fd, data.get(fd["key"]), fd["label"], errors) for fd in m["fields"] if fd["key"] in data}
            if errors:
                return None, errors
            has_snap = bool(cur.get("prediction_snapshot_at"))
            if new_snapshot:
                if not any(clean.get(k) for k in PRED_FIELDS[1:]):
                    return None, ["新快照要寫預測量產季別或技術判斷"]
                if has_snap:
                    r.setdefault("eval_history", []).append(copy.deepcopy(cur))
                cur = {fd["key"]: _default(fd) for fd in m["fields"]}
                cur.update({k: v for k, v in clean.items() if k in PRED_FIELDS})
                cur["prediction_snapshot_at"] = now_iso()
            else:
                changed = [k for k in PRED_FIELDS if k in clean and clean[k] != cur.get(k)]
                if has_snap and changed:
                    return None, ["預測快照寫下後不能改；要改預測請「新增一筆快照」"]
                clean.pop("prediction_snapshot_at", None)  # DI-062：快照時間只由伺服器寫
                if not has_snap and any(clean.get(k) for k in PRED_FIELDS[1:]):
                    clean["prediction_snapshot_at"] = now_iso()
                if r.get("core", {}).get("status") == "approved":  # DI-062：核准後改實際結果要留紀錄
                    diff = {k: [cur.get(k), v] for k, v in clean.items() if k not in PRED_FIELDS and cur.get(k) != v}
                    if diff:
                        r.setdefault("eval_changes", []).append({"at": now_iso(), "note": "核准後修改", "changed": diff})
                        r["eval_changes"] = r["eval_changes"][-50:]
                cur.update(clean)
            r.setdefault("modules", {})[EVAL] = cur
            r["core"]["updated_at"] = now_iso()
            self._write(recs)
            return r, []

    def import_records(self, incoming, dry_run: bool = True) -> dict:
        schema = self.schema
        items = incoming.get("records") if isinstance(incoming, dict) else incoming
        if not isinstance(items, list):
            raise ValueError("格式不對：要是 records 陣列，或直接是陣列")
        if len(items) > MAX_IMPORT:
            raise ValueError(f"一次最多匯入 {MAX_IMPORT} 筆")
        with self.lock:
            recs = self.records()
            seen = {dup_key(r, schema) for r in recs}
            add, skipped, bad, moved_all = [], [], [], set()
            for i, raw in enumerate(items, 1):
                rec, errors, moved = normalize(raw, schema)
                if not errors and EVAL in rec["modules"]:
                    errors = _first_snapshot(rec["modules"][EVAL])
                label = f"第 {i} 筆" + (f"（{rec['core'].get('case_alias')}）" if rec.get("core", {}).get("case_alias") else "")
                if errors:
                    bad.append({"row": i, "label": label, "errors": errors}); continue
                dk = dup_key(rec, schema)
                if dk in seen:
                    skipped.append({"row": i, "label": label, "reason": "重複（面板廠＋案名已存在或同批重複）"}); continue
                seen.add(dk)
                moved_all.update(moved)
                add.append(rec)
            if not dry_run and add:
                if len(recs) + len(add) > MAX_RECORDS:
                    raise ValueError(f"最多 {MAX_RECORDS} 筆")
                t = now_iso()
                for rec in add:
                    rec["record_id"] = self._new_id(recs + add)
                    rec["core"].update(status="pending", created_at=t, updated_at=t, reviewed_by="", reviewed_at=None,
                                       review_note="匯入")
                self._write(recs + add)
            return {"dry_run": dry_run, "added": len(add), "skipped": skipped, "errors": bad,
                    "moved_to_extra": sorted(moved_all), "written": (not dry_run) and bool(add)}


def _first_snapshot(ev: dict) -> list[str]:
    """新填報或匯入時帶預測：快照時間一律由伺服器寫「寫下的當下」（DI-062）。
    請求或匯入檔自己帶的時間不採用，另存成 claimed_snapshot_at（來源宣稱的時間），畫面上標示、不當成快照時間。"""
    if not ev:
        return []
    claimed = ev.pop("prediction_snapshot_at", None)
    if any(ev.get(k) for k in PRED_FIELDS[1:]):
        ev["prediction_snapshot_at"] = now_iso()
        if claimed and str(claimed) != ev["prediction_snapshot_at"]:
            ev["claimed_snapshot_at"] = str(claimed)[:40]
    return []


# ---------------------------------------------------------------- 查詢、匯出、統計

def visible(recs: list[dict], schema: dict, include: str = "approved") -> list[dict]:
    if include == "all":
        return recs
    want = set(schema.get("public_visible_status") or ["approved"]) if include == "approved" else {include}
    return [r for r in recs if (r.get("core") or {}).get("status") in want]


def filters(schema: dict) -> list[tuple[str, str, list]]:
    """篩選器：enabled 的 select 欄位（core 與開著的模組；不含審核者專用模組）。"""
    out = []
    for path, label, fd in columns(schema):
        if fd["type"] == "select" and not fd.get("system"):
            out.append((path, label, fd.get("options", [])))
    return out


def apply_filters(recs: list[dict], schema: dict, q: dict) -> list[dict]:
    allowed = {p for p, _, _ in filters(schema)}
    text = str(q.get("q") or "").strip().lower()
    out = []
    for r in recs:
        if any(k in allowed and v and str(get_path(r, k) or "") != v for k, v in q.items()):
            continue
        if text and text not in json.dumps([r.get("core"), r.get("extra_attributes")], ensure_ascii=False).lower():
            continue
        out.append(r)
    return out


def _cell(v) -> str:
    if v is None:
        return ""
    if isinstance(v, list):
        v = "、".join(map(str, v))
    s = str(v)
    return "'" + s if s.startswith(FORMULA_START) else s


def export_rows(recs: list[dict], schema: dict, reviewer: bool = False) -> tuple[list[str], list[list[str]]]:
    cols = columns(schema, reviewer=reviewer)
    extra = sorted({k for r in recs for k in (r.get("extra_attributes") or {})}) if extra_enabled(schema) else []
    head = ["record_id"] + [lbl for _, lbl, _ in cols] + [f"extra.{k}" for k in extra]
    rows = [[r["record_id"]] + [_cell(get_path(r, p)) for p, _, _ in cols]
            + [_cell((r.get("extra_attributes") or {}).get(k)) for k in extra] for r in recs]
    return head, rows


def to_csv(recs: list[dict], schema: dict, reviewer: bool = False) -> str:
    head, rows = export_rows(recs, schema, reviewer)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow([_cell(h) for h in head])
    w.writerows(rows)
    return "\ufeff" + buf.getvalue()


def to_json(recs: list[dict], schema: dict, reviewer: bool = False) -> str:
    """只含 enabled 欄位（與 CSV 同一套欄位規則）。"""
    out = []
    for r in recs:
        o = {"record_id": r["record_id"], "core": {}, "modules": {}}
        for fd in core_fields(schema):
            o["core"][fd["key"]] = copy.deepcopy(r.get("core", {}).get(fd["key"]))
        for mk, m in modules(schema, reviewer=reviewer):
            o["modules"][mk] = {fd["key"]: copy.deepcopy((r.get("modules", {}).get(mk) or {}).get(fd["key"]))
                                for fd in module_fields(m)}
        if extra_enabled(schema):
            o["extra_attributes"] = copy.deepcopy(r.get("extra_attributes") or {})
        out.append(o)
    return json.dumps({"schema_version": schema.get("schema_version"), "records": out}, ensure_ascii=False, indent=1)


def _q(s) -> int | None:
    m = _QUARTER.match(str(s or "").strip())
    return int(m.group(1)) * 4 + int(m.group(2)) - 1 if m else None


def _snap_q(at) -> int | None:
    """快照時間（ISO）所在的季：2026-12-29 → 2026Q4。"""
    try:
        d = datetime.fromisoformat(str(at)[:10])
    except ValueError:
        return None
    return d.year * 4 + (d.month - 1) // 3


def eval_metrics(recs: list[dict], today: date | None = None) -> dict:
    today = today or datetime.now(timezone.utc).date()
    cur_q = today.year * 4 + (today.month - 1) // 3
    # DI-062：退件的不算；驗證日期早於快照（事後才補登已知結果的預測）不算進命中率和季別誤差，另外列筆數
    # DI-093（12-29）：(1) 以第一次快照的預測算命中與誤差——結果出來前「新增快照」改成對的，不會讓命中率變好；
    #                  (2) 寫下時預測的季別已經到了或過了（不晚於快照那季）不算預測，另外列筆數
    rows = []
    for r in recs:
        if (r.get("core") or {}).get("status") == "rejected":
            continue
        e = r.get("modules", {}).get(EVAL) or {}
        hist = [h for h in (r.get("eval_history") or []) if isinstance(h, dict) and h.get("prediction_snapshot_at")]
        first = hist[0] if hist else e
        rows.append((e, first, bool(hist)))
    ev = [e for e, _, _ in rows]
    late = [e for e, f, _ in rows if e.get("verified_at") and f.get("prediction_snapshot_at")
            and str(e["verified_at"])[:10] < str(f["prediction_snapshot_at"])[:10]]
    hindsight = [e for e, f, _ in rows if e.get("verified_at") and not any(e is x for x in late)
                 and _q(f.get("predicted_mp_quarter")) is not None and _snap_q(f.get("prediction_snapshot_at")) is not None
                 and _q(f.get("predicted_mp_quarter")) <= _snap_q(f.get("prediction_snapshot_at"))]
    used = [(e, f, h) for e, f, h in rows if e.get("verified_at")
            and not any(e is x for x in late) and not any(e is x for x in hindsight)]
    verified = [e for e, _, _ in used]

    def hit(e, f, resnap):
        if not resnap:
            return e.get("actual_outcome") == "as_predicted"
        a, p = _q(e.get("actual_mp_quarter")), _q(f.get("predicted_mp_quarter"))
        return e.get("actual_outcome") == "as_predicted" and a is not None and a == p
    hits = [e for e, f, h in used if hit(e, f, h)]
    errs = [abs(_q(e.get("actual_mp_quarter")) - _q(f.get("predicted_mp_quarter"))) for e, f, _ in used
            if _q(e.get("actual_mp_quarter")) is not None and _q(f.get("predicted_mp_quarter")) is not None]
    breakdown: dict[str, int] = {}
    for e in verified:
        k = e.get("error_category") or "（沒填）"
        breakdown[k] = breakdown.get(k, 0) + 1
    due = [e for e in ev if not e.get("verified_at") and _q(e.get("predicted_mp_quarter")) is not None
           and _q(e.get("predicted_mp_quarter")) < cur_q]
    return {"predicted": sum(1 for e in ev if e.get("prediction_snapshot_at")), "verified": len(verified),
            "hit_rate": (len(hits) / len(verified)) if verified else None,
            "quarter_error": (sum(errs) / len(errs)) if errs else None, "quarter_error_n": len(errs),
            "error_breakdown": dict(sorted(breakdown.items(), key=lambda x: -x[1])),
            "pending_verification": len(due), "late_entries": len(late), "hindsight_entries": len(hindsight),
            "resnapshotted": sum(1 for _, _, h in used if h)}
