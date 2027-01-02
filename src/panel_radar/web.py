"""NAS 網頁版（`web` 指令）：只有 Freddy 連得到的周報查找網站。

- 資料：NAS 上的 repo 複本（公開 repo，不用權杖）每隔幾小時 git 拉一次；蒐集和週報照舊在 GitHub Actions 跑。
- 頁面：首頁（最新一期、週報通知）、查找（機型篩選、全文）、歷期週報、分析、「我沒看過的」、更正。
- 更正：在機型頁填，存在 NAS（web-state/corrections），網頁馬上套用；選「送到 GitHub」才會以
  CSV 檔放上 corrections/web-* 分支並開 Pull Request（公開 repo），Wei Che 在 GitHub 手動合併到 main 後，
  下次蒐集與週報才生效，網路新聞不能覆蓋。不直接寫 main。
- 已看紀錄存在 NAS（web-state/seen.json），不上傳。
- 登入：.env 的 WEB_PASSWORD；連錯 5 次鎖 10 分鐘；cookie 只給同網站、JS 讀不到。
- 不接 GitHub Pages、不寄信、不載入外部檔案；只有「出處」連結指向原文網站。
"""

from __future__ import annotations

import base64
import copy
import csv
import fcntl
import gzip
import hashlib
import hmac
import io
import json
import logging
import os
import re
import secrets
import shutil
import subprocess
import threading
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, parse_qsl, quote, urlencode, urlsplit
from zoneinfo import ZoneInfo

from jinja2 import Environment, FileSystemLoader, select_autoescape

from . import analytics, archive, corrections, innovation, report, signals, strategy, submission
from .config import ROOT
from .db import DB
from .schema import Confidence, PanelRecord
# 分析頁圖表（SVG）12-29 瘦身時搬到 web_charts.py；web.chart_scatter 這類舊寫法照舊可用
from .web_charts import (  # noqa: F401
    CH_H, CH_PAD, CH_W, CHM_H, CHM_PAD, CHM_W, CIEM_H, CIEM_PAD, CIEM_W, DASH_CHARTS, DRILL_MAX, ISSUE_CHART_MAX, _is_oled,
    analysis_charts, chart_bars, chart_cie, chart_issue_counts, chart_makers, chart_scatter, dist_items, maker_links,
    scatter_note,
)

log = logging.getLogger(__name__)

WEB_VERSION = "1.25.0"

# 導覽（12-25 改版：顯示架構師視角）。桌機上方 nav_main＋「更多」；手機下方分頁列 nav_tabs＋「更多」
NAV_MAIN = [{"href": "/", "label": "本週重點"}, {"href": "/signals", "label": "市場訊號"},
            {"href": "/strategy", "label": "策略分析"}, {"href": "/innovation", "label": "發想室"},
            {"href": "/search", "label": "查找"}]
NAV_MORE = [{"href": "/analysis", "label": "分析"}, {"href": "/unseen", "label": "沒看過的"}, {"href": "/issues", "label": "歷期週報"}, {"href": "/rank", "label": "排行榜"},
            {"href": "/compare", "label": "並排比較"}, {"href": "/corrections", "label": "更正"}, {"href": "/submit", "label": "面板填報"},
            {"href": "/howto", "label": "怎麼用"}, {"href": "/status", "label": "狀態與更新"},
            {"href": "/settings", "label": "設定"}]  # DI-116：可以自己調的東西都在這一頁
NAV_TABS = [{"href": "/", "short": "重點", "icon": "★"}, {"href": "/signals", "short": "訊號", "icon": "◆"},
            {"href": "/search", "short": "查找", "icon": "⌕"}, {"href": "/unseen", "short": "沒看過", "icon": "●"}]
# 手機「更多」＝桌機「更多」加上沒有放進分頁列的主要頁面
NAV_TAB_MORE = [n for n in NAV_MAIN if n["href"] not in {t["href"] for t in NAV_TABS}] + NAV_MORE
# 12-29 瘦身：選單可以自己排（footer「自訂選單」，只記在這台裝置）。上面是預設；這裡是全部頁面＋手機分頁列用的短名
_TAB_INFO = {t["href"]: t for t in NAV_TABS}
_SHORT = {"/strategy": "策略", "/innovation": "發想", "/analysis": "分析", "/issues": "歷期", "/rank": "排行",
          "/compare": "比較", "/corrections": "更正", "/submit": "填報", "/howto": "怎麼用", "/status": "狀態", "/settings": "設定"}
NAV_ALL = [{"href": n["href"], "label": n["label"], "short": _TAB_INFO.get(n["href"], {}).get("short") or _SHORT.get(n["href"], n["label"]),
            "icon": _TAB_INFO.get(n["href"], {}).get("icon", "")} for n in NAV_MAIN + NAV_MORE]
NAV_DEFAULT = {"main": [n["href"] for n in NAV_MAIN], "tabs": [t["href"] for t in NAV_TABS]}
TZ = ZoneInfo("Asia/Taipei")
HERE = Path(__file__).resolve().parent
STATIC = HERE / "web_static"
SESSION_DAYS = 30
LOCK_FAILS, LOCK_MINUTES = 5, 10
DEVICE_DAYS = 365  # DI-063：登入成功過的瀏覽器記號（di_d），外網全體暫停時這台還能登入
EXT_MIN_PW, EXT_SESSION_DAYS, EXT_LOCK_FAILS = 16, 7, 30  # 外網（Tailscale Funnel）：密碼至少 16 字、登入 7 天、全外網 10 分鐘連錯 30 次暫停
EXT_SLOW_SECONDS = 10  # DI-063（12-29）：外網暫停時，沒登入過的瀏覽器不是全擋，而是全部外網合計每 10 秒只收一次密碼
# DI-101（12-29）：登入頁只顯示這幾句固定訊息；網址 ?e= 帶別的字一律不顯示
LOGIN_MESSAGES = {"out": "已登出", "all-out": "已全部登出，所有裝置都要重新登入"}
CODE_PATHS = ("src/", "requirements.txt", "nas/web/")
EDIT_FIELDS = [(h, f) for h, f in corrections.SHEET_COLUMNS
               if f not in ("brand", "model", "match_size", "match_res", "exclude", "note")]
_BAD_LEAD = ("=", "+", "@", "\t", "\r")
LOGIN_ORIGIN_HELP = ("來源不對：瀏覽器送來的網址和 NAS 看到的對不上，所以沒有登入。先重新整理這頁再登入一次；"
                     "還是不行，打開這個網站的 /version.json 看 commit，再把 commit 告訴 Claude。")
GZIP_MIN = 1400
GZIP_TYPES = {"text/html", "text/css", "application/javascript", "text/javascript", "application/json", "text/csv"}


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def tw(dt: datetime | str | None, fmt: str = "%Y-%m-%d %H:%M") -> str:
    if not dt:
        return ""
    if isinstance(dt, str):
        try:
            dt = datetime.fromisoformat(dt)
        except ValueError:
            return dt
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(TZ).strftime(fmt)


# ---------------------------------------------------------------- 設定與狀態檔


@dataclass
class Settings:
    repo_dir: Path = ROOT
    state_dir: Path = ROOT / "web-state"
    password: str = ""
    host: str = "127.0.0.1"
    port: int = 8792
    cookie_secure: bool = True
    sync_hours: float = 2.0
    git_sync: bool = False
    github_token: str = ""
    github_repo: str = "weichehuang11-cyber/display-intel"
    web_url: str = ""

    @classmethod
    def from_env(cls) -> "Settings":
        e = os.environ.get
        repo = Path(e("DI_REPO_DIR") or ROOT)
        return cls(
            repo_dir=repo,
            state_dir=Path(e("DI_STATE_DIR") or (repo / "web-state")),
            password=(e("WEB_PASSWORD") or "").strip(),
            host=e("WEB_HOST") or "127.0.0.1",
            port=int(e("WEB_PORT") or 8792),
            cookie_secure=(e("WEB_COOKIE_SECURE") or "1") != "0",
            sync_hours=float(e("WEB_SYNC_HOURS") or 2),
            git_sync=(e("WEB_GIT_SYNC") or "0") == "1",
            github_token=(e("WEB_GITHUB_TOKEN") or "").strip(),
            github_repo=e("WEB_GITHUB_REPO") or "weichehuang11-cyber/display-intel",
            web_url=(e("WEB_URL") or "").strip(),
        )


class StateFileBroken(ValueError):
    """狀態檔讀不到或格式錯誤時，拒絕整份寫回（DI-067），免得一次寫入把舊資料蓋光。"""


_BROKEN: dict[str, str] = {}  # 讀壞的狀態檔路徑 → 原因；修好（或刪掉）前不寫回
# 寫入前先留一份 .bak 的狀態檔（DI-067：筆記、更正、關注這類手動累積、壞了不能重算的）
BACKUP_FILES = {"notes.json", "pending.json", "watch.json", "watch_prefs.json", "correction_meta.json", "rumor_review.json",
                "prefs.json"}


def _mark_broken(path: Path, why: str):
    if str(path) not in _BROKEN:
        stamp = datetime.now(TZ).strftime("%Y%m%d-%H%M%S")
        try:  # 原檔留著不動，另存一份 .broken 方便比對
            shutil.copyfile(path, path.with_name(f"{path.name}.broken-{stamp}"))
        except OSError:
            pass
        log.error("狀態檔 %s %s：先不寫入，免得蓋掉舊資料（已另存 .broken）", path.name, why)
    _BROKEN[str(path)] = why


def broken_state_files() -> dict[str, str]:
    return {Path(k).name: v for k, v in _BROKEN.items()}


def _read_json(path: Path, default, strict: bool = True):
    """讀狀態檔。檔案不存在＝預設值；讀不到或格式錯誤：strict 時記成「壞了」並拒絕之後的寫回（DI-067），
    非 strict（已看紀錄、登入、同步結果這類可以重來的）照舊當成空的。"""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        _BROKEN.pop(str(path), None)
        return default
    except OSError as exc:
        if strict:
            _mark_broken(path, f"讀不到（{type(exc).__name__}）")
        return default
    try:
        v = json.loads(text)
    except ValueError:
        if strict:
            _mark_broken(path, "格式錯誤")
        return default
    _BROKEN.pop(str(path), None)
    return v


def _write_json(path: Path, obj, mode: int = 0o600):
    if str(path) in _BROKEN:
        _read_json(path, None)  # 再讀一次：已經修好或移走就放行
        if str(path) in _BROKEN:
            raise StateFileBroken(f"{path.name} 讀不到或格式錯誤（{_BROKEN[str(path)]}），為了不蓋掉舊資料這次沒有存。"
                                  f"請修好或移走這個檔案（原檔已另存 {path.name}.broken-日期）")
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.name in BACKUP_FILES and path.exists():
        try:
            shutil.copyfile(path, path.with_name(path.name + ".bak"))
            os.chmod(path.with_name(path.name + ".bak"), mode)
        except OSError:
            pass
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    os.chmod(tmp, mode)
    os.replace(tmp, path)


UNDO_SECONDS = 30 * 60
UNDO_KEEP = 30


class State:
    """NAS 上的狀態檔（不進 git）：已看紀錄、登入、更正、同步結果。"""

    def __init__(self, root: Path):
        self.root = root
        self.lock = threading.RLock()
        (root / "corrections").mkdir(parents=True, exist_ok=True)

    # 已看紀錄 ---------------------------------------------------------
    @property
    def seen_path(self) -> Path:
        return self.root / "seen.json"

    def seen(self) -> dict:
        with self.lock:
            s = _read_json(self.seen_path, None, strict=False)
            if not s:
                # 第一次開：一週前以前的東西都當作看過，只列最近的
                s = {"baseline": (now_utc() - timedelta(days=7)).isoformat(), "items": {}}
                _write_json(self.seen_path, s)
            s.setdefault("items", {})
            return s

    def mark_seen(self, items: dict[str, object]) -> dict[str, object]:
        """items：key → 當時的數值（沒有數值用 None）。回傳每個 key 原本的紀錄（沒看過是 None），復原用。"""
        if not items:
            return {}
        with self.lock:
            s = self.seen()
            at = now_utc().isoformat()
            prev = {}
            for k, v in items.items():
                k = str(k)[:300]
                prev[k] = s["items"].get(k)
                s["items"][k] = {"at": at, "v": v}
            if len(s["items"]) > 20000:  # 太舊的刪掉，檔案不會一直長大
                keep = sorted(s["items"].items(), key=lambda kv: kv[1].get("at", ""))[-15000:]
                s["items"] = dict(keep)
            _write_json(self.seen_path, s)
            return prev

    def restore_seen(self, prev: dict[str, object]):
        """把 mark_seen 回傳的原本紀錄放回去：原本沒看過的刪掉。"""
        with self.lock:
            s = self.seen()
            for k, old in prev.items():
                if old is None:
                    s["items"].pop(k, None)
                else:
                    s["items"][k] = old
            _write_json(self.seen_path, s)

    # 復原 -------------------------------------------------------------
    # 只記在記憶體：網站重開就不能復原（30 分鐘內、最近 UNDO_KEEP 個動作）
    def push_undo(self, kind: str, data: dict, label: str) -> str:
        with self.lock:
            if not hasattr(self, "undos"):
                self.undos = {}
            now = time.time()
            self.undos = {k: v for k, v in self.undos.items() if now - v["t"] < UNDO_SECONDS}
            while len(self.undos) >= UNDO_KEEP:
                self.undos.pop(min(self.undos, key=lambda k: self.undos[k]["t"]))
            uid = secrets.token_urlsafe(9)
            self.undos[uid] = {"kind": kind, "data": data, "label": label, "t": now}
            return uid

    def undo(self, uid: str) -> tuple[bool, str]:
        with self.lock:
            u = getattr(self, "undos", {}).pop(str(uid), None)
            if not u or time.time() - u["t"] >= UNDO_SECONDS:
                return False, "這個動作已經不能復原了（超過 30 分鐘或網站重開過）"
            if u["kind"] == "seen":
                self.restore_seen(u["data"])
            elif u["kind"] == "prefs":
                self.restore_prefs(u["data"])
            elif u["kind"] == "seenw":
                self.restore_seen(u["data"]["seen"])
                self.restore_watch(u["data"]["watch"])
            elif u["kind"] == "watch":
                self.restore_watch(u["data"])
            elif u["kind"] in ("pending", "pending_new"):
                rows = self.pending()
                for p in rows:
                    old = u["data"].get(p.get("csv"))
                    if old and p.get("status") not in ("pushed", "restored"):  # I49：已還原的保留「已還原」
                        p["status"] = old
                self.save_pending(rows)
            return True, "已復原：" + u["label"]

    # 關注機型 ---------------------------------------------------------
    @property
    def watch_path(self) -> Path:
        return self.root / "watch.json"

    def watches(self) -> dict:
        """key → {"at": 開始關注或上次看過的時間, "snap": {欄位名稱: 當時的值}}"""
        with self.lock:
            return _read_json(self.watch_path, {})

    def set_watch(self, key: str, snap: dict | None) -> dict:
        """snap=None 取消關注。回傳 {key: 原本的紀錄（沒關注是 None）}，復原用。"""
        with self.lock:
            w = self.watches()
            prev = {key: w.get(key)}
            if snap is None:
                w.pop(key, None)
            else:
                w[key] = {"at": now_utc().isoformat(), "snap": snap}
            if len(w) > 500:  # 不會真的關注這麼多，防止檔案亂長
                w = dict(sorted(w.items(), key=lambda kv: kv[1].get("at", ""))[-500:])
            _write_json(self.watch_path, w)
            return prev

    def ack_watch(self, snaps: dict) -> dict:
        """看過關注機型的變動：把快照換成現在的值。只改有在關注的。回傳原本的紀錄。"""
        with self.lock:
            w = self.watches()
            prev = {}
            for k, sn in snaps.items():
                if k in w and w[k].get("snap") != sn:
                    prev[k] = w[k]
                    w[k] = {"at": now_utc().isoformat(), "snap": sn}
            if prev:
                _write_json(self.watch_path, w)
            return prev

    def restore_watch(self, prev: dict):
        with self.lock:
            w = self.watches()
            for k, old in prev.items():
                if old is None:
                    w.pop(k, None)
                else:
                    w[k] = old
            _write_json(self.watch_path, w)

    # Wave 5A：關注的分組、類型、門檻（側檔，不動 watch.json 的格式）與靜音品牌 ---------
    @property
    def watch_prefs_path(self) -> Path:
        return self.root / "watch_prefs.json"

    def watch_prefs(self) -> dict:
        """{"types": {key: pm|brand|tech}, "groups": {key: 分組名}, "thr": {key: {"sdr": 50, …}}}。
        watch.json 裡沒有出現在 types 的紀錄＝機型（舊紀錄不受影響）。"""
        with self.lock:
            p = _read_json(self.watch_prefs_path, {})
        p = p if isinstance(p, dict) else {}
        return {k: dict(p[k]) if isinstance(p.get(k), dict) else {} for k in ("types", "groups", "thr")}

    def set_watch_pref(self, kind: str, key: str, value) -> None:
        """kind：types／groups／thr；value 是空的就刪掉這一項。"""
        if kind not in ("types", "groups", "thr"):
            raise ValueError("不認得的設定")
        with self.lock:
            p = self.watch_prefs()
            if value in (None, "", {}):
                p[kind].pop(key, None)
            else:
                p[kind][key] = value
            _write_json(self.watch_prefs_path, p)

    @property
    def muted_path(self) -> Path:
        return self.root / "muted_brands.json"

    def muted_brands(self) -> list[str]:
        with self.lock:
            v = _read_json(self.muted_path, [])
        return [str(b) for b in v if isinstance(b, str) and b.strip()][:200] if isinstance(v, list) else []

    def set_muted(self, brand: str, on: bool) -> list[str]:
        brand = (brand or "").strip()[:60]
        with self.lock:
            cur = [b for b in self.muted_brands() if b.casefold() != brand.casefold()]
            if on and brand:
                cur.append(brand)
            _write_json(self.muted_path, sorted(cur, key=str.casefold))
            return cur

    # 更正 -------------------------------------------------------------
    @property
    def pending_path(self) -> Path:
        return self.root / "corrections" / "pending.json"

    def pending(self) -> list[dict]:
        with self.lock:
            return _read_json(self.pending_path, [])

    def save_pending(self, rows: list[dict]):
        with self.lock:
            _write_json(self.pending_path, rows)

    # I47：更正附的來源網址存側檔（以 csv 檔名為鍵），不改更正 CSV 的格式
    @property
    def correction_meta_path(self) -> Path:
        return self.root / "correction_meta.json"

    def correction_meta(self) -> dict:
        with self.lock:
            m = _read_json(self.correction_meta_path, {})
            return m if isinstance(m, dict) else {}

    def set_correction_meta(self, name: str, meta: dict):
        with self.lock:
            m = self.correction_meta()
            m[name] = meta
            _write_json(self.correction_meta_path, m)

    # 傳聞對答案（Batch 2B I55）---------------------------------------
    # 以訊號 id（events.id）為鍵：{"mark": confirmed|refuted, "at": 標記時間, "title": 當時標題, "src": 當時來源}。
    # 只記人工判斷，不改 events 與原始資料；title／src 只是方便日後對照的快照。
    @property
    def rumor_review_path(self) -> Path:
        return self.root / "rumor_review.json"

    def rumor_reviews(self) -> dict:
        with self.lock:
            return signals.clean_reviews(_read_json(self.rumor_review_path, {}))

    def set_rumor_review(self, sid: int, mark: str, meta: dict | None = None) -> dict:
        """mark：confirmed／refuted；其他值（clear）＝取消標記。回傳原本的紀錄（沒有是 None）。"""
        with self.lock:
            r = self.rumor_reviews()
            k = str(int(sid))
            prev = r.get(k)
            if mark in signals.REVIEW_LABEL:
                r[k] = {"mark": mark, "at": now_utc().isoformat(),
                        **{x: str((meta or {}).get(x, ""))[:160] for x in ("title", "src")}}
            else:
                r.pop(k, None)
            _write_json(self.rumor_review_path, r)
            return prev

    # DI-113 我的設定（以前只存在瀏覽器）-------------------------------------------
    # web-state/prefs.json：{鍵: {"v": 瀏覽器存的字串（JSON）或 None, "at": 改的時間}}。只收 PREF_KEYS 列的鍵、每項有大小上限。
    @property
    def prefs_path(self) -> Path:
        return self.root / "prefs.json"

    def prefs(self) -> dict:
        with self.lock:
            raw = _read_json(self.prefs_path, {})
        return clean_prefs(raw)

    def set_prefs(self, changes: dict) -> tuple[dict, dict]:
        """changes：{鍵: 字串或 None（刪掉）}。回傳（改完的全部, 改之前那幾項，復原用）。"""
        at = now_utc().isoformat()
        with self.lock:
            cur = self.prefs()
            prev = {k: cur.get(k) for k in changes}
            for k, v in changes.items():
                if k not in PREF_KEYS:
                    raise ValueError("不認得的設定：" + str(k)[:40])
                if v is not None and (not isinstance(v, str) or len(v) > PREF_MAX_LEN):
                    raise ValueError(f"「{PREF_KEYS[k]}」太大了（上限 {PREF_MAX_LEN // 1000} KB），沒有存")
                cur[k] = {"v": v, "at": at}
            _write_json(self.prefs_path, cur)
            return cur, prev

    def restore_prefs(self, prev: dict):
        """復原：寫回原本的值，但時間用現在（各裝置才知道要換回來）；原本沒有的寫成 None（各裝置刪掉自己那份）。"""
        at = now_utc().isoformat()
        with self.lock:
            cur = self.prefs()
            for k, old in prev.items():
                cur[k] = {"v": (old or {}).get("v"), "at": at}
            _write_json(self.prefs_path, cur)

    # Wave 7A 筆記、收藏與報告狀態 -------------------------------------------
    @property
    def notes_path(self) -> Path:
        return self.root / "notes.json"

    def notes(self) -> dict:
        with self.lock:
            raw = _read_json(self.notes_path, {})
        out = {}
        for e in (raw.values() if isinstance(raw, dict) else []):
            c = clean_note_entry(e)
            if c:
                out[note_key(c["type"], c["val"])] = c
        return out

    def note_update(self, typ: str, val: str, label: str, op: str, data: dict) -> dict | None:
        """改一筆筆記／收藏；全部清空就刪掉那筆。回傳改完的紀錄（刪掉回 None）。"""
        t = note_target(typ, val, label)
        if not t:
            raise ValueError("這個對象不能記筆記或收藏")
        with self.lock:
            n = self.notes()
            k = note_key(t["type"], t["val"])
            if k not in n and len(n) >= NOTES_MAX:  # DI-076：到上限不再默默刪最舊的，改成擋下來說清楚
                raise ValueError(f"筆記和收藏已經有 {NOTES_MAX} 筆（上限），沒有新增；請先到筆記頁刪掉不用的")
            base = n.get(k) or (t | {"note": "", "tags": [], "cmts": [], "bm": False, "report": False})
            e = clean_note_entry(note_apply(base | {"label": t["label"]}, op, data, now_utc().isoformat()))
            if e is None:
                n.pop(k, None)
            else:
                n[k] = e
            _write_json(self.notes_path, n)
            return e

    def migrate_model_notes(self, snap: "Snapshot") -> int:
        """DI-066：機型紀錄被合併、key 變了以後，把「機型」筆記搬到現在那一筆（新 key 已經有筆記就不動，兩筆都留著）。"""
        with self.lock:
            n = self.notes()
            moved = 0
            for k, e in list(n.items()):
                if e["type"] != "model" or e["val"] in snap.records:
                    continue
                alt = resolve_key(snap, e["val"])
                if len(alt) != 1:
                    continue
                nk = note_key("model", alt[0])
                if nk in n:
                    continue
                n[nk] = e | {"val": alt[0]}
                n.pop(k, None)
                moved += 1
            if moved:
                _write_json(self.notes_path, n)
            return moved

    # 同步 -------------------------------------------------------------
    def sync_info(self) -> dict:
        return _read_json(self.root / "sync.json", {}, strict=False)

    def save_sync(self, info: dict):
        _write_json(self.root / "sync.json", info, mode=0o644)


# ---------------------------------------------------------------- 登入


class Auth:
    def __init__(self, password: str, state: State, secure: bool):
        self._pw = hashlib.sha256(password.encode("utf-8")).digest()
        self.pw_len = len(password)
        self.state = state
        self.secure = secure
        # 連錯鎖定以來源（IP）分開算：外網有人亂試，不會把 Freddy 自己（tailnet）也鎖在外面
        self.fails: dict[str, list[float]] = {}
        self.locked: dict[str, float] = {}
        self.ext_fails: list[float] = []  # 所有外網（Funnel）來源合計，太多就暫停外網登入
        self.ext_locked_until = 0.0
        self.ext_slow_next = 0.0  # 暫停期間下一次可以收沒登入過的瀏覽器密碼的時間
        self.lock = threading.Lock()

    @property
    def path(self) -> Path:
        return self.state.root / "sessions.json"

    @property
    def pw_ver(self) -> str:
        """密碼版本（DI-064）：密碼改了，舊的登入一律失效。只存雜湊的雜湊前 16 碼，推不回密碼。"""
        return hashlib.sha256(b"di-session|" + self._pw).hexdigest()[:16]

    def _sessions(self) -> dict:
        data = _read_json(self.path, {}, strict=False)
        now = now_utc().isoformat()
        # 有效的登入：{token 雜湊: {"exp", "at", "ext", "pv"}}。舊格式（只有到期時間、不知道是哪個密碼登入的）視為失效
        pv = self.pw_ver
        return {k: v for k, v in (data.items() if isinstance(data, dict) else [])
                if isinstance(v, dict) and str(v.get("exp", "")) > now and v.get("pv") == pv}

    def device_token(self) -> str:
        """這台瀏覽器的記號：隨機 id＋用密碼雜湊簽的 HMAC。改密碼後自動失效，不用存檔。"""
        did = secrets.token_urlsafe(12)
        return did + "." + hmac.new(self._pw, b"di-device|" + did.encode(), hashlib.sha256).hexdigest()[:32]

    def device_ok(self, cookie_header: str | None) -> bool:
        tok = _cookie(cookie_header, "di_d") or ""
        did, _, sig = tok.partition(".")
        if not did or not sig:
            return False
        want = hmac.new(self._pw, b"di-device|" + did.encode(), hashlib.sha256).hexdigest()[:32]
        return hmac.compare_digest(sig, want)

    def logout_all(self):
        """DI-064：全部登出（懷疑密碼外流時用）。"""
        with self.lock:
            _write_json(self.path, {})

    def unlock_all(self):
        with self.lock:
            self.fails.clear(); self.locked.clear(); self.ext_fails = []; self.ext_locked_until = 0.0

    def login(self, password: str, client: str = "", external: bool = False,
              known_device: bool = False) -> tuple[str | None, str]:
        """client：來源 IP（代理轉來的最後一個 X-Forwarded-For）；external：從 Tailscale Funnel（外網）進來；
        known_device：瀏覽器帶著之前登入成功留下的 di_d 記號（DI-063：外網全體暫停時不擋這台，單一來源的連錯鎖定照舊）。"""
        with self.lock:
            t = time.time()
            until = self.locked.get(client, 0.0)
            if t < until:
                return None, f"連錯太多次，請 {int((until - t) // 60) + 1} 分鐘後再試"
            if external:
                if t < self.ext_locked_until and not known_device:
                    # DI-063：不整個擋住（不然誰都能讓 Freddy 在外面登不進去）；改成全部外網合計每 EXT_SLOW_SECONDS 秒收一次
                    if t < self.ext_slow_next:
                        wait = int(self.ext_slow_next - t) + 1
                        return None, (f"外網登入限速中（有人一直試密碼）：請 {wait} 秒後再按一次登入；"
                                      "用過的瀏覽器、家裡 Tailscale 不受影響")
                    self.ext_slow_next = t + EXT_SLOW_SECONDS
                if self.pw_len < EXT_MIN_PW:
                    return None, f"外網登入要 {EXT_MIN_PW} 字以上的密碼：請在 NAS 的 web-secrets/.env 改 WEB_PASSWORD，或改用 Tailscale"
            ok = hmac.compare_digest(hashlib.sha256((password or "").encode("utf-8")).digest(), self._pw)
            if not ok:
                f = [x for x in self.fails.get(client, []) if t - x < LOCK_MINUTES * 60] + [t]
                self.fails[client] = f
                if external:
                    self.ext_fails = [x for x in self.ext_fails if t - x < LOCK_MINUTES * 60] + [t]
                    if len(self.ext_fails) >= EXT_LOCK_FAILS:
                        self.ext_locked_until = t + LOCK_MINUTES * 60
                        self.ext_fails = []
                        log.warning("外網 %d 分鐘內連錯 %d 次，暫停外網登入 %d 分鐘", LOCK_MINUTES, EXT_LOCK_FAILS, LOCK_MINUTES)
                if len(self.fails) > 2000:  # 防止記太多來源
                    self.fails = {k: v for k, v in self.fails.items() if v and t - v[-1] < LOCK_MINUTES * 60}
                if len(f) >= LOCK_FAILS:
                    self.locked[client] = t + LOCK_MINUTES * 60
                    self.fails.pop(client, None)
                    return None, f"連錯 {LOCK_FAILS} 次，鎖 {LOCK_MINUTES} 分鐘"
                return None, "密碼不對"
            self.fails.pop(client, None)
            token = secrets.token_urlsafe(32)
            s = self._sessions()
            days = EXT_SESSION_DAYS if external else SESSION_DAYS
            now = now_utc()
            s[hashlib.sha256(token.encode()).hexdigest()] = {"exp": (now + timedelta(days=days)).isoformat(),
                                                             "at": now.isoformat(), "ext": bool(external), "pv": self.pw_ver}
            _write_json(self.path, s)
            return token, ""

    def check(self, cookie_header: str | None, external: bool = False) -> bool:
        """external：這個請求從外網（Funnel）來。家裡登入的 30 天 cookie 同一個主機名稱外網也送得到（cookie 不分埠），
        所以外網只接受外網登入的，或登入不到 7 天的（DI-064）。"""
        tok = _cookie(cookie_header, "di_s")
        if not tok:
            return False
        e = self._sessions().get(hashlib.sha256(tok.encode()).hexdigest())
        if not e:
            return False
        if external and not e.get("ext"):
            return str(e.get("at", "")) > (now_utc() - timedelta(days=EXT_SESSION_DAYS)).isoformat()
        return True

    def logout(self, cookie_header: str | None):
        tok = _cookie(cookie_header, "di_s")
        if not tok:
            return
        with self.lock:
            s = self._sessions()
            s.pop(hashlib.sha256(tok.encode()).hexdigest(), None)
            _write_json(self.path, s)

    def cookie(self, token: str, max_age: int = SESSION_DAYS * 86400, name: str = "di_s") -> str:
        return (f"{name}={token}; Path=/; Max-Age={max_age}; HttpOnly; SameSite=Strict"
                + ("; Secure" if self.secure else ""))


def _cookie(header: str | None, name: str) -> str | None:
    for part in (header or "").split(";"):
        k, _, v = part.strip().partition("=")
        if k == name and v:
            return v
    return None


# ---------------------------------------------------------------- git 同步


def _git(repo: Path, *args, timeout: int = 300) -> tuple[int, str]:
    p = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=timeout)
    return p.returncode, (p.stdout + p.stderr).strip()


def git_head(repo: Path) -> str:
    code, out = _git(repo, "rev-parse", "--short=7", "HEAD", timeout=20)
    return out if code == 0 and re.fullmatch(r"[0-9a-f]{7,40}", out) else ""


REBUILD_FILES = ("nas/web/Dockerfile", "nas/web/docker-compose.yml")
REBUILD_NOTE = ("這次更新改了 {files}：要在 NAS 執行 cd /volume1/homes/display-intel/repo/nas/web && "
                "sudo docker compose up -d --build 才會生效（自動重開只會用舊的映像和設定）")


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def image_outdated(repo: Path) -> list[str]:
    """DI-069：容器映像是用哪一版 Dockerfile／compose 建的（Dockerfile 把兩個檔複製到 DI_BUILD_DIR），
    和 repo 現在的不同就回傳檔名。不在容器裡（沒有 DI_BUILD_DIR）回空的。
    映像裡的複本讀不到（舊映像權限太嚴）當成不知道，不誤報要重 build；repo 裡的檔不見了仍列出。"""
    d = os.environ.get("DI_BUILD_DIR", "")
    if not d:
        return []
    out = []
    for f in REBUILD_FILES:
        built, now = Path(d) / Path(f).name, repo / f
        try:
            now_b = now.read_bytes()
        except OSError:
            out.append(Path(f).name)
            continue
        try:
            built_b = built.read_bytes()
        except OSError:
            continue
        if built_b != now_b:
            out.append(Path(f).name)
    return out


def startup_notes(repo: Path, state_root: Path) -> list[str]:
    """啟動時要讓 Freddy 在狀態頁看到的事：自動退版（DI-061）、套件沒裝成（DI-061）、映像要重 build（DI-069）。"""
    notes = []
    rb = _read_json(state_root / "rollback.json", {}) or {}
    if rb.get("bad"):
        notes.append(f"{tw(rb.get('at'))} 版本 {str(rb['bad'])[:7]} 連續啟動失敗，已自動退回上一版 {str(rb.get('to', ''))[:7]}")
    pe = _read_text(state_root / "pydeps-error")
    if pe:
        notes.append(f"{tw(pe)} Python 套件沒有裝成功，先用上次裝好的套件在跑；requirements.txt 或網路修好後重開就會重裝")
    stale = image_outdated(repo)
    pending = _read_json(state_root / REBUILD_STATE, {}) or {}
    if os.environ.get("DI_BUILD_DIR"):  # 映像記得自己用哪一版建的：以它為準，舊提醒不再需要
        if pending:
            _unlink(state_root / REBUILD_STATE)
        pending = {}
    files = list(dict.fromkeys(stale + list(pending.get("files") or [])))
    if files:
        notes.append(REBUILD_NOTE.format(files="、".join(files)))
    return notes


def _unlink(path: Path):
    try:
        path.unlink()
    except OSError:
        pass


REBUILD_STATE = "rebuild-needed.json"  # DI-069（12-29）：要重 build 的提醒存獨立檔，重開或下一次同步都不會蓋掉


def _remember_rebuild(state_root: Path, files: list[str], commit: str):
    old = _read_json(state_root / REBUILD_STATE, {}) or {}
    names = list(dict.fromkeys(list(old.get("files") or []) + [Path(f).name for f in files]))
    _write_json(state_root / REBUILD_STATE, {"files": names, "commit": commit, "at": now_utc().isoformat()}, mode=0o644)


def _is_code(f: str) -> bool:
    return f.startswith(CODE_PATHS)


def _head_confirmed(repo: Path, state_root: Path) -> bool:
    """現在的 HEAD 是不是確定能跑：沒有啟動失敗紀錄（boot-fails 是 0 或沒有），或就是 refs/keep/good。"""
    raw = _read_text(state_root / "boot-fails")
    if not raw or raw == "0":
        return True
    c1, head = _git(repo, "rev-parse", "-q", "--verify", "HEAD", timeout=20)
    c2, good = _git(repo, "rev-parse", "-q", "--verify", "refs/keep/good", timeout=20)
    return c1 == 0 and c2 == 0 and head == good


def git_sync(repo: Path, state_root: Path) -> dict:
    """從 GitHub 拉最新 main（公開 repo，不用權杖）。回傳 changed / code_changed / files / error。

    DI-083（12-29）：有一版程式在這台啟動失敗（bad-commit）時，GitHub 上之後的 commit 如果跟壞版比只多了資料
    （Actions 每天的蒐集），程式維持現在這版、只更新資料檔；等有改程式的新 commit 才換程式。"""
    state_root.mkdir(parents=True, exist_ok=True)
    with open(state_root / ".git.lock", "w") as lockf:
        fcntl.flock(lockf, fcntl.LOCK_EX)
        before = git_head(repo)
        code, out = _git(repo, "fetch", "--depth", "1", "origin", "main")
        if code != 0:
            return {"changed": False, "code_changed": False, "error": "git fetch 失敗：" + out[-300:], "commit": before}
        code, remote = _git(repo, "rev-parse", "--short=7", "FETCH_HEAD", timeout=20)
        if code != 0 or remote == before:
            return {"changed": False, "code_changed": False, "commit": before, "error": "" if code == 0 else remote,
                    "remote": remote if code == 0 else ""}
        bad = _read_text(state_root / "bad-commit")
        if bad and bad.startswith(remote):  # DI-061：這版啟動失敗、已退回上一版，等 GitHub 上有新的 commit
            return {"changed": False, "code_changed": False, "commit": before, "remote": remote,
                    "error": f"GitHub 上最新的 {remote} 在這台啟動失敗，已退回上一版 {before}；等修好的新版本再更新"}
        if bad:
            c1, since_bad = _git(repo, "diff", "--name-only", bad, "FETCH_HEAD", timeout=60)
            if c1 == 0 and not any(_is_code(f) for f in since_bad.splitlines()):
                return _sync_data_only(repo, state_root, before, remote, bad) | {"remote": remote}
        code, names = _git(repo, "diff", "--name-only", "HEAD", "FETCH_HEAD", timeout=60)
        files = names.splitlines() if code == 0 else []
        if _head_confirmed(repo, state_root):  # DI-083：只有確定能跑的版本才記成「上一版」，壞版不會被當退路
            _git(repo, "update-ref", "refs/keep/previous", "HEAD", timeout=20)  # DI-061：留住上一版，啟動失敗時 entry.sh 退回
        code, out = _git(repo, "reset", "--hard", "FETCH_HEAD")
        if code != 0:
            return {"changed": False, "code_changed": False, "error": "git reset 失敗：" + out[-300:], "commit": before}
        _git(repo, "update-ref", "-d", "refs/keep/bad", timeout=20)
        _git(repo, "reflog", "expire", "--expire=now", "--all", timeout=60)
        _git(repo, "gc", "--prune=now", "--quiet", timeout=600)  # 只留最新一版、上一版和確定能跑的那版
        code_changed = (not files) or any(_is_code(f) for f in files)
        res = {"changed": True, "code_changed": code_changed, "files": files[:50], "commit": git_head(repo),
               "before": before, "error": "", "remote": remote}
        for f in ("bad-commit", "rollback.json", "data-only.json"):  # 新版本拉下來了，之前的退版紀錄不再適用
            _unlink(state_root / f)
        rebuild = [f for f in files if f in REBUILD_FILES]
        if rebuild:  # DI-069：這兩個檔改了，docker restart 不會套用
            _remember_rebuild(state_root, rebuild, res["commit"])
            res["note"] = REBUILD_NOTE.format(files="、".join(Path(f).name for f in rebuild))
        return res


def _sync_data_only(repo: Path, state_root: Path, before: str, remote: str, bad: str) -> dict:
    """DI-083：程式留在確定能跑的這版，只把資料檔換成 GitHub 上最新的。"""
    info = _read_json(state_root / "data-only.json", {}) or {}
    if info.get("remote") == remote:
        return {"changed": False, "code_changed": False, "commit": before, "error": "",
                "note": f"程式停在 {before}（{bad[:7]} 啟動失敗），資料已是 GitHub 上最新的 {remote}"}
    code, names = _git(repo, "diff", "--name-only", "HEAD", "FETCH_HEAD", timeout=60)
    data_files = [f for f in names.splitlines() if f and not _is_code(f)] if code == 0 else []
    if data_files:
        code, out = _git(repo, "checkout", "--no-overlay", "FETCH_HEAD", "--", *data_files, timeout=120)
        if code != 0:
            return {"changed": False, "code_changed": False, "commit": before, "error": "只更新資料失敗：" + out[-300:]}
    _write_json(state_root / "data-only.json", {"remote": remote, "bad": bad, "at": now_utc().isoformat()}, mode=0o644)
    return {"changed": bool(data_files), "code_changed": False, "files": data_files[:50], "commit": before,
            "before": before, "error": "",
            "note": f"程式停在 {before}（{bad[:7]} 啟動失敗），只更新資料到 GitHub 上最新的 {remote}；有改程式的新版本才會換程式"}


# ---------------------------------------------------------------- 快照（每次同步或更正後重建）


def _num(v):
    return f"{v:g}" if isinstance(v, (int, float)) and not isinstance(v, bool) else (v or "")


def _price_usd(rec: PanelRecord):
    try:
        v = analytics.rec_price_usd(rec)
        return round(v) if v else None
    except Exception:
        return None


def _cpu_vendor(rec: PanelRecord) -> str:
    try:
        from .ihv import cpu_vendor
        return cpu_vendor(rec.spec) or ""
    except Exception:
        return ""


# I32：解析度的常見叫法，查找頁打「WQXGA」「2.8K」「4K」也找得到。只放筆電常見、各家說法一致的；
# 同一個解析度有多種叫法時全部列（例如 2560×1600 有人叫 WQXGA、有人叫 QHD+ 或 2.5K）
RES_ALIASES = {
    (1366, 768): ["HD", "WXGA"], (1920, 1080): ["FHD", "Full HD", "1080p"], (1920, 1200): ["WUXGA", "FHD+"],
    (2256, 1504): ["2.2K"], (2240, 1400): ["2.2K"], (2560, 1440): ["QHD", "WQHD", "1440p", "2K"],
    (2560, 1600): ["WQXGA", "QHD+", "2.5K"], (2880, 1800): ["2.8K", "3K"], (2880, 1920): ["2.8K", "3K"],
    (3000, 2000): ["3K"], (3072, 1920): ["3K"], (3200, 2000): ["3.2K"], (3456, 2234): ["3.5K"],
    (3840, 2160): ["UHD", "4K", "2160p"], (3840, 2400): ["WQUXGA", "UHD+", "4K"],
}


# DI-UI-05：「2K」全站只有一種口徑＝2560×1440（和 QHD 同一個）；2160×1440 不叫 2K。怎麼用頁（howto.html #res2k）照這個寫。
RES_2K = (2560, 1440)


# DI-UI-03/04：這些叫法在查找頁與 Ctrl+K 要「整個詞」才算中（HD 不中 FHD／QHD、2K 不中 2.2K）；
# 小寫、多字的（full hd）在比對前把空白拿掉。數字寫法（2560x1600）不在這裡，照舊子字串比對。
RES_WORDS = sorted({a.lower() for v in RES_ALIASES.values() for a in v})


def res_aliases(w, h) -> list[str]:
    """I32：解析度 → 常見叫法；也放「2560x1600」（x）與「2560*1600」，打哪種都找得到。"""
    try:
        w, h = int(w), int(h)
    except (TypeError, ValueError):
        return []
    if w <= 0 or h <= 0:
        return []
    return [f"{w}x{h}", f"{w}*{h}"] + RES_ALIASES.get((w, h), [])


def _res_of(rec: PanelRecord):
    s = rec.spec
    if s.res_w and s.res_h:
        return s.res_w, s.res_h
    m = re.match(r"\s*(\d{3,4})\D+(\d{3,4})", rec.res_inferred or "")
    return (int(m.group(1)), int(m.group(2))) if m else (None, None)


def model_row(rec: PanelRecord) -> dict:
    s = rec.spec
    size = s.size_inch or rec.size_inferred
    known, total = analytics.completeness(rec)
    return {
        "k": rec.key, "b": s.brand or "", "m": s.model or "", "sz": size or None,
        "t": s.panel_tech or "", "r": f"{s.res_w}×{s.res_h}" if s.res_w and s.res_h else (rec.res_inferred or ""),
        "rw": s.res_w or 0, "rh": s.res_h or 0, "hz": s.refresh_hz or None, "sdr": s.sdr_nits or None, "p3": s.dci_p3_pct or None,
        "mk": rec.maker or "", "pm": s.panel_model or "", "tc": "是" if s.touch is True else ("否" if s.touch is False else ""),
        "usd": _price_usd(rec), "c": rec.confidence.value, "cpu": s.cpu_platform or "", "gpu": s.gpu or "",
        "cv": _cpu_vendor(rec),
        "fs": tw(rec.first_seen, "%Y-%m-%d"), "lu": tw(rec.last_updated, "%Y-%m-%d"),
        "q": analytics.quarter_of(rec) or "", "done": round(known / total * 100) if total else 0,
        "manual": any(fs.kind == "manual" for fs in rec.field_sources.values()),
        "x": " ".join(str(x) for x in [s.brand, s.model, s.panel_tech, s.panel_maker, rec.maker, s.panel_model,
                                       s.display_marketing_name, s.cpu_platform, s.gpu, s.surface, s.backplane,
                                       " ".join(s.certifications or []), " ".join(s.vrr_tech or []),
                                       " ".join(s.low_power_tech or []), " ".join(s.display_power_tech or []),
                                       " ".join(res_aliases(*_res_of(rec)))] if x),
    }


_DIFF = re.compile(r"來源數值不一致：\w+（(.+?) vs (.+?)，")


def visible_flags(rec: PanelRecord) -> list[str]:
    """查核提醒：只差大小寫、空白的「來源數值不一致」（Gram Book vs gram Book）不是真的不一致，不顯示。"""
    out = []
    for f in rec.flags or []:
        m = _DIFF.search(str(f))
        if m and re.sub(r"\s+", "", m.group(1)).lower() == re.sub(r"\s+", "", m.group(2)).lower():
            continue
        out.append(f)
    return out


def field_rows(rec: PanelRecord) -> list[dict]:
    """機型頁：每個有值的欄位＋出處。"""
    s = rec.spec.model_dump()
    out = []
    for f, label in report.FIELD_LABELS.items():
        v = s.get(f)
        if v in (None, "", []) or f in ("brand", "model"):
            continue
        if isinstance(v, bool):
            v = "是" if v else "否"
        elif isinstance(v, list):
            v = "、".join(map(str, v))
        src = rec.source_of(f)
        out.append({"f": f, "label": label, "v": _num(v), "src": src.label, "url": archive.safe_url(src.url),
                    "manual": src.kind == "manual", "evidence": (rec.spec.evidence or {}).get(f, "")[:300],
                    "corroborated": "、".join(rec.corroborated.get(f, []))})
    return out


def edit_values(rec: PanelRecord) -> dict:
    s = rec.spec
    out = {}
    for _, f in EDIT_FIELDS:
        if f == "res":
            v = f"{s.res_w}x{s.res_h}" if s.res_w and s.res_h else ""
        elif f == "touch":
            v = "是" if s.touch is True else ("否" if s.touch is False else "")
        else:
            v = getattr(s, f, None)
            v = _num(v) if v is not None else ""
        out[f] = str(v)
    return out


# 「沒看過的」只放值得看的：一看就知道的組合（Apple 用 Apple 處理器）、樣本少於 30 款、「其他」類別都不算趨勢
TRIVIAL_PAIRS = {frozenset(p) for p in [("品牌", "處理器平台"), ("長寬比", "處理器平台"), ("品牌", "長寬比")]}
CROSS_MIN_BASE = 30
CROSS_MAX_SIGNALS = 5


def _signal(key, kind, title, detail, link, v=None, thr=None) -> dict:
    return {"key": key, "kind": kind, "title": title, "detail": detail, "link": link, "v": v, "thr": thr}


def build_signals(records: list[PanelRecord], an: dict, now: datetime) -> list[dict]:
    """「我沒看過的」趨勢訊號。key 固定、v 是數值；數值變動超過 thr 時又算沒看過。"""
    sig = []
    week = now.astimezone(TZ).strftime("%G-W%V")
    qt = an.get("qt") or {}
    quarters = qt.get("quarters") or []
    models = qt.get("models") or {}
    if len(quarters) >= 2 and models.get(quarters[-1], 0) >= 20 and models.get(quarters[-2], 0) >= 20:
        q1, q2 = quarters[-2], quarters[-1]  # 兩季都至少 20 款才算（款數少的季變化只是雜訊）
        for d in qt.get("dims") or []:
            for b, pp in (d.get("shift") or {}).items():
                if pp is not None and abs(pp) >= 8:
                    sig.append(_signal(f"qt:{d['name']}:{b}:{q2}", "季度趨勢",
                                       f"{d['name']}：「{b}」{q2} 比 {q1} {'+' if pp > 0 else ''}{pp} 個百分點",
                                       f"{q2} {qt['models'].get(q2, 0)} 款、{q1} {qt['models'].get(q1, 0)} 款（統一口徑）",
                                       "/analysis#qt", pp, 5))
    for t in an.get("tech") or []:
        try:
            cur, base = int(str(t["share"]).rstrip("%")), int(str(t["base_share"]).rstrip("%"))
        except (KeyError, ValueError):
            continue
        if t.get("count", 0) >= 3 and abs(cur - base) >= 10:
            sig.append(_signal(f"tech:{t['feature']}:{week}", "技術提及率",
                               f"{t['feature']} 最近 7 天 {cur}%，前 30 天 {base}%", t.get("desc", ""), "/analysis#tech",
                               cur - base, 10))
    for w in an.get("wow") or []:
        if w.get("arrow") in ("▲", "▼"):
            sig.append(_signal(f"wow:{w['metric']}:{week}", "週對週", f"{w['metric']} {w['arrow']} {w['delta']}",
                               f"最近 7 天 {w['now']}、前 7 天 {w['prev']}", "/analysis#wow", None))
    first: dict[tuple, datetime] = {}
    for r in records:
        if r.confidence == Confidence.E or not r.maker or not r.spec.brand:
            continue
        k = (r.spec.brand, r.maker)
        if k not in first or r.first_seen < first[k]:
            first[k] = r.first_seen
    for (b, m), at in first.items():
        if now - at <= timedelta(days=30):
            sig.append(_signal(f"bm:{b}:{m}", "品牌 × 面板廠", f"第一次看到 {b} 用 {m} 的面板",
                               f"最早出現 {tw(at, '%Y-%m-%d')}", "/search?q=" + quote(f"{b} {m}"), None))
    cross = [t for t in an.get("cross_tables") or []
             if (t.get("v") or 0) >= 0.3 and not t.get("insufficient") and (t.get("base") or 0) >= CROSS_MIN_BASE
             and frozenset((t.get("rname"), t.get("cname"))) not in TRIVIAL_PAIRS and "「其他」" not in (t.get("finding") or "")]
    for t in sorted(cross, key=lambda t: -(t.get("v") or 0))[:CROSS_MAX_SIGNALS]:
        sig.append(_signal(f"cross:{t['title']}", "交叉分析", f"{t['title']}（關聯 {t['v']:.2f}）", t.get("finding") or "",
                           f"/analysis/cross?t={quote(t['title'])}", round(t["v"], 2), 0.05))
    for r in an.get("rumor") or []:
        try:
            fresh = int(r.get("days", 999)) <= 14
        except (TypeError, ValueError):
            fresh = False
        if fresh:
            sig.append(_signal(f"rumor:{r['name']}", "傳聞", f"{r['name']}" + (f"：{r['detail']}" if r.get("detail") else ""),
                               f"{r.get('first_seen', '')} 起，還沒被證實", "/analysis#rumor", None))
    return sig


def compute_analysis(db: DB, records: list[PanelRecord], cfg: dict, now: datetime) -> dict:
    analytics.configure_price(cfg)
    try:  # 154：額外的料號命名規則（config.yaml panel_extra_rules）
        from . import panel_decode
        panel_decode.configure_extra_rules(cfg)
    except Exception as exc:
        log.warning("料號額外規則設定失敗：%s", exc)
    an: dict = {}
    period = now - timedelta(days=7)

    def safe(name, fn):
        try:
            an[name] = fn()
        except Exception as exc:  # 一項分析壞掉不影響其他頁面
            log.warning("分析「%s」失敗：%s", name, exc)
            an[name] = None

    vis = [r for r in records if r.confidence != Confidence.E]
    safe("qt", lambda: analytics.quarterly_trends(records, eligible_keys=report.backfill_keys(db)))
    safe("tech", lambda: analytics.tech_mentions(vis, period))
    safe("wow", lambda: analytics.week_over_week(vis, period, min_n=report.WOW_MIN_N))  # DI-107：樣本太少不畫箭頭
    safe("bm", lambda: analytics.brand_maker_matrix(vis))
    safe("rumor", lambda: analytics.rumor_tracker(records, now))
    cm = analytics.cross_models(records)
    safe("price", lambda: analytics.price_spec_matrix(cm))
    safe("cross_tables", lambda: analytics.cross_tables(cm))
    for t in an.get("cross_tables") or []:
        t.setdefault("v", 0)  # 樣本不足的組合沒有關聯強度（12-23 資料出現），排序時要有值，不然整個分析頁出錯
    safe("profile", lambda: analytics.profile_table(cm))
    safe("median", lambda: analytics.median_table(cm))
    safe("fill", lambda: analytics.to_fill(vis, now, top=30))
    an["cross_n"] = len(cm)
    safe("oled_trend", lambda: analytics.oled_trend(an.get("qt")))  # 156：在 trend_bars 之前算，只讀 counts
    if an.get("qt"):
        try:
            report.trend_bars(an["qt"])  # 每季的橫條分段（網頁用 SVG 畫，不用 inline style）
        except Exception as exc:
            log.warning("季度趨勢橫條失敗：%s", exc)
    return an


@dataclass
class Snapshot:
    built: datetime
    records: dict[str, PanelRecord]
    rows: list[dict]
    base_updated: dict[str, str]
    events: dict[str, list[dict]]
    issues: list[dict]
    issue_by_date: dict[str, dict]
    issue_search: list[dict]
    analysis: dict
    signals: list[dict]
    commit: str
    data_at: str
    last_run: dict
    issue_alias: dict = field(default_factory=dict)  # DI-082：舊網址（當時信件主旨的日期）→ 現在的期別日期
    overlay: dict = field(default_factory=dict)
    market: list = field(default_factory=list)
    moves: dict = field(default_factory=dict)  # DI-066：合併重複紀錄時的舊 key → 新 key（db.key_moves）
    checks: dict = field(default_factory=dict)  # DI-108：和週報信、Excel「資料查核」同一份 health.build 結果


def pending_items(state: State, repo_corrections: Path) -> tuple[list[dict], set[str]]:
    """還沒進 repo 的網頁更正（含只存在 NAS 的）。回傳（更正項目, 已在 repo 的檔名）。"""
    in_repo = {p.name for p in repo_corrections.glob("*.csv")} if repo_corrections.is_dir() else set()
    out = []
    for p in state.pending():
        if p.get("status") in ("withdrawn", "restored") or p.get("csv") in in_repo:  # I49：已還原＝不再套用
            continue
        rows = list(csv.reader(io.StringIO(p.get("csv_text", ""))))
        items, _ = corrections.parse_rows(rows, f"網頁更正 {p.get('csv')}")
        out += items
    return out, in_repo


def _run_stats(raw) -> dict:
    """runs.stats（JSON）只留首頁健康那句要用的：sources、source_errors 的來源名稱、llm_probe。"""
    try:
        st = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    if not isinstance(st, dict):
        return {}
    out = {}
    if isinstance(st.get("sources"), dict):
        out["sources"] = {str(k): v for k, v in st["sources"].items()}
    if isinstance(st.get("source_errors"), dict):
        out["source_errors"] = {str(k): True for k in st["source_errors"]}
    if isinstance(st.get("llm_probe"), dict):
        out["llm_probe"] = {str(k): v for k, v in st["llm_probe"].items()}
    return out


def build_snapshot(settings: Settings, state: State, cfg: dict) -> Snapshot:
    src = Path(cfg["report"]["database"])
    view = state.root / "view.sqlite"
    tmp = state.root / "view.sqlite.tmp"
    if src.exists():
        shutil.copyfile(src, tmp)
        os.replace(tmp, view)
    db = DB(view)
    try:
        base = {r.key: r.last_updated.isoformat() for r in db.all_panels()}
        cfg2 = copy.deepcopy(cfg)
        repo_corr = corrections.corrections_dir(cfg)
        cfg2["corrections_dir"] = str(repo_corr)
        extra, in_repo = pending_items(state, repo_corr)
        cfg2["corrections"] = list(cfg.get("corrections") or []) + extra
        stats = corrections.apply(db, cfg2)
        db.conn.commit()
        recs = db.all_panels()
        now = now_utc()
        by_key = {r.key: r for r in recs}
        rows = [model_row(r) for r in recs if r.confidence != Confidence.E]
        events: dict[str, list[dict]] = {}
        for e in db.conn.execute("SELECT * FROM events WHERE category='panel' ORDER BY id"):
            try:
                p = json.loads(e["payload"])
                k = (p.get("record") or {}).get("key")
            except ValueError:
                continue
            if not k:
                continue
            events.setdefault(k, []).append({
                "at": tw(e["created_at"]), "kind": archive.KIND_LABEL.get(e["kind"], e["kind"]),
                "sent": tw(e["reported_at"], "%Y-%m-%d") if e["reported_at"] else "",
                "changes": "；".join(f"{report.FIELD_LABELS.get(f, f)}：{report._fmt(o) or '—'} → {report._fmt(n) or '—'}"
                                    for f, (o, n) in (p.get("changes") or {}).items()),
                "tag": {"manual": "人工更正", "backfill": "回溯", "watch": "關注清單"}.get(p.get("tag"), ""),
                "iso": e["created_at"] or "", "raw": {f: list(v) for f, v in (p.get("changes") or {}).items()
                                                      if isinstance(v, (list, tuple)) and len(v) == 2},
                "src": e["source_name"] or "", "url": archive.safe_url(e["source_url"])})
        by_date = archive.reported_events(db)
        maild = archive.mail_dates(db)  # DI-082：當時信件主旨上的日期（和網頁期別不同的才有）
        issue_alias = {m: d for d, m in maild.items() if d in by_date and m not in by_date}
        dates = sorted(by_date, reverse=True)
        issue_by_date, issues, search = {}, [], []
        for d in dates:
            iss = archive.build_issue(db, by_date[d])
            iss["mail_date"] = maild.get(d, "")
            issue_by_date[d] = iss
            issues.append({"date": d, "counts": iss["counts"], "mail_date": maild.get(d, ""),
                           "sent_new": archive.sent_new_count(iss.get("sent", ""))})  # DI-095 補修：列表也標寄出時的數字
            for kind, cards in iss["sections"].items():
                for c in cards:
                    search.append({"d": d, "k": archive.KIND_LABEL.get(kind, kind), "n": f"{c['brand']} {c['model']}".strip(),
                                   "s": c["screen"], "key": c.get("key", ""),
                                   "t": " ".join([c["brand"], c["model"], c["screen"], c["panel"], c["bright"], c["gamut"],
                                                  c["touch"], c["changes"]])})
            for r in iss["platform"]:
                search.append({"d": d, "k": "平台", "n": f"{r['vendor']} {r['tech']}".strip(), "s": r["summary"][:100],
                               "t": " ".join([r["vendor"], r["tech"], r["summary"]])})
            for r in iss["fab"]:
                search.append({"d": d, "k": "面板廠", "n": f"{r['maker']} {r['site']}".strip(), "s": r["summary"][:100],
                               "t": " ".join([r["maker"], r["site"], r["status"], r["summary"]])})
            for r in iss["industry"]:
                search.append({"d": d, "k": "產業", "n": r["title"][:80], "s": r["note"][:100],
                               "t": r["title"] + " " + r["note"] + " " + (r.get("title_orig") or "")})
        an = compute_analysis(db, recs, cfg, now)
        sig = build_signals(recs, an, now)
        market = signals.build(db, by_key, now)
        moves = db.key_moves()
        run = db.conn.execute("SELECT stage, finished, stats FROM runs ORDER BY id DESC LIMIT 1").fetchone()
        last_run = {"stage": run["stage"], "finished": tw(run["finished"]), "iso": run["finished"] or "",
                    "stats": _run_stats(run["stats"])} if run else {}
        checks = site_checks(db, cfg2, now, recs)
    finally:
        db.close()
    code, data_at = 1, ""
    if (settings.repo_dir / ".git").exists():
        for db_name in ("data/panel-radar.sqlite", "data/intel.sqlite"):
            code, data_at = _git(settings.repo_dir, "log", "-1", "--format=%cI", "--", db_name, timeout=20)
            if code == 0 and data_at:
                break
    return Snapshot(built=now, records=by_key, rows=rows, base_updated=base, events=events, issues=issues,
                    issue_by_date=issue_by_date, issue_alias=issue_alias, issue_search=search, analysis=an, signals=sig, market=market,
                    commit=git_head(settings.repo_dir) if (settings.repo_dir / ".git").exists() else "",
                    data_at=tw(data_at) if code == 0 else "", last_run=last_run, moves=moves, checks=checks,
                    overlay={"changed": stats.get("changed", 0), "pending": len(extra), "errors": stats.get("errors", []),
                             "unmatched": stats.get("unmatched", []), "in_repo": sorted(in_repo)})


def _norm_model_part(s: str) -> str:
    """key 的機型段去掉吋記號（DI-081：舊 key 可能是 macbookair15" 或 macbookair15inch）。"""
    from .verify import strip_inch
    s = strip_inch(s)
    return re.sub(r"(\d)(?:inch(?:es)?)", r"\1", s)


def resolve_key(snap: "Snapshot", key: str) -> list[str]:
    """找不到的機型 key（品牌|機型|尺寸|技術|解析度）→ 目前同品牌、同機型、還在報告裡的紀錄。尺寸、技術、解析度對得上的優先。"""
    k, hops = key or "", 0
    moves = getattr(snap, "moves", None) or {}
    while k in moves and hops < 20:  # DI-066：合併時記下的搬家紀錄最準，先照它找
        k, hops = moves[k], hops + 1
    if hops and k in snap.records and snap.records[k].confidence != Confidence.E:
        return [k]
    parts = (key or "").split("|")
    if len(parts) < 2 or not parts[0] or not parts[1]:
        return []
    from .verify import model_core
    parts[1] = _norm_model_part(parts[1])
    # 同品牌、同機型；機型也比對 model_core（DI-027 合併後，「Zenbook Duo 2026」的舊連結要找得到「Zenbook Duo (2026)」）
    cands = [k for k, r in snap.records.items() if r.confidence != Confidence.E and k.split("|")[0] == parts[0]
             and (_norm_model_part(k.split("|")[1]) == parts[1]
                  or (getattr(r, "spec", None) is not None and model_core(r.spec) == parts[1]))]
    for i in (2, 3, 4):  # 逐項收窄，收到沒有就停在上一層
        if len(parts) > i and parts[i] not in ("", "?"):
            narrower = [k for k in cands if len(k.split("|")) > i and k.split("|")[i] == parts[i]]
            if narrower:
                cands = narrower
    return sorted(cands)


# ---------------------------------------------------------------- 並排比較、排行榜

COMPARE_MAX = 4
HIGHER_BETTER = {"sdr_nits", "hdr_peak_nits", "srgb_pct", "dci_p3_pct", "adobe_rgb_pct", "ntsc_pct", "refresh_hz",
                 "color_depth_bit", "mini_led_zones", "pwm_hz", "screen_to_body_pct", "uniformity_pct", "res_w", "res_h",
                 "_ppi", "_done"}
LOWER_BETTER = {"response_ms", "delta_e", "reflectance_pct", "panel_power_w", "vrr_min_hz", "panel_thickness_mm", "_usd"}


def compare_table(snap: "Snapshot", keys: list[str]) -> dict:
    """2～4 款逐欄對照：只列至少一款有值的欄位；值不一樣的列標出來，數值欄位標最好的（越大越好或越小越好）。
    找不到的 key 先用 resolve_key 換成目前的紀錄，還是找不到就略過並列在 missing。"""
    recs, missing = [], []
    for k in keys[:COMPARE_MAX]:
        rec = snap.records.get(k)
        if not rec:
            alt = resolve_key(snap, k)
            rec = snap.records.get(alt[0]) if len(alt) == 1 else None
        if rec and rec.confidence != Confidence.E and rec.key not in [r.key for r in recs]:
            recs.append(rec)
        elif not rec:
            missing.append(k)
    rows = []

    def add(f, label, vals, raw):
        shown = [("" if v in (None, "", []) else v) for v in vals]
        if not any(x != "" for x in shown):
            return
        best = set()
        nums = [(i, x) for i, x in enumerate(raw) if isinstance(x, (int, float)) and not isinstance(x, bool)]
        if len(nums) >= 2 and (f in HIGHER_BETTER or f in LOWER_BETTER):
            target = (max if f in HIGHER_BETTER else min)(x for _, x in nums)
            if len({x for _, x in nums}) > 1:
                best = {i for i, x in nums if x == target}
        rows.append({"f": f, "label": label, "vals": shown, "diff": len({str(x) for x in shown}) > 1, "best": best})

    dumps = [r.spec.model_dump() for r in recs]
    rows_meta = [model_row(r) for r in recs]
    add("_conf", "可信度", [r.confidence.label for r in recs], [None] * len(recs))
    add("_ppi", "像素密度 PPI", [_num(r.ppi) if r.ppi else "" for r in recs], [r.ppi for r in recs])
    add("_usd", "美元起價（約）", [f"${m['usd']:,.0f}" if m["usd"] else "" for m in rows_meta], [m["usd"] for m in rows_meta])
    add("_done", "規格完整度 %", [m["done"] for m in rows_meta], [m["done"] for m in rows_meta])
    for f, label in report.FIELD_LABELS.items():
        if f in ("brand", "model", "price", "price_currency"):
            continue
        vals, raw = [], []
        for d in dumps:
            v = d.get(f)
            raw.append(v)
            if isinstance(v, bool):
                v = "是" if v else "否"
            elif isinstance(v, list):
                v = "、".join(map(str, v))
            vals.append(_num(v) if v not in (None, "", []) else "")
        if f == "panel_maker":
            vals = [r.maker or v for r, v in zip(recs, vals)]
        add(f, label, vals, raw)
    add("_fs", "第一次看到", [m["fs"] for m in rows_meta], [None] * len(recs))
    add("_lu", "最後更新", [m["lu"] for m in rows_meta], [None] * len(recs))
    return {"recs": recs, "rows": rows, "missing": missing, "sel": [r.key for r in recs], "series": compare_series(recs)}


# ---------------------------------------------------------------- I22／I44 兩期週報比較

ISSUE_CARD_FIELDS = ("screen", "bright", "gamut", "panel", "touch", "price", "derived", "changes", "confidence")


def _cur_key(snap: "Snapshot", k: str) -> str:
    """週報卡片的 key 後來被合併或更正：同品牌同機型只剩一款就換成目前的 key，否則照舊。"""
    if not k or k in snap.records:
        return k
    alt = resolve_key(snap, k)
    return alt[0] if len(alt) == 1 else k


def issue_keys(snap: "Snapshot", d: str) -> list[str]:
    """某一期四個機型段落裡的機型 key（去重、照期內順序；換成目前資料的 key）。"""
    iss = snap.issue_by_date.get(d) or {}
    out: list[str] = []
    for sec, _ in archive.SECTIONS:
        for c in (iss.get("sections") or {}).get(sec) or []:
            k = _cur_key(snap, c.get("key") or "")
            if k and k not in out:
                out.append(k)
    return out


def issue_models(snap: "Snapshot") -> dict:
    """I22：最近兩期（新到舊）的機型 key，給查找頁「比兩期」用；只有一期或沒有期數時 dates 少於 2。"""
    dates = [i["date"] for i in snap.issues[:2]]
    return {"dates": dates, "keys": {d: issue_keys(snap, d) for d in dates}}


def issue_pair(snap: "Snapshot", a: str, b: str) -> dict | None:
    """I44：兩期週報並排。a、b 不是既有期數回 None；選同一期回 same=True（不算差異）。
    每個段落各列兩期的卡片，標出「只在這一期」（另一期任何段落都沒有這款）與「內容不同」（兩期都有、卡片內容或段落不一樣）。"""
    if a not in snap.issue_by_date or b not in snap.issue_by_date:
        return None
    if a == b:
        return {"a": a, "b": b, "same": True, "sections": [], "only_a": 0, "only_b": 0, "changed": 0}
    if a < b:  # 左邊放較新的一期
        a, b = b, a

    def index(d):
        out = {}
        for sec, _ in archive.SECTIONS:
            for c in (snap.issue_by_date[d].get("sections") or {}).get(sec) or []:
                k = _cur_key(snap, c.get("key") or "") or (c.get("brand", "") + "|" + c.get("model", ""))
                out.setdefault(k, (sec, c))
        return out

    ia, ib = index(a), index(b)

    def sig(sec, c):
        return (sec,) + tuple(str(c.get(f) or "") for f in ISSUE_CARD_FIELDS)

    def mark(k, sec, c, other):
        if k not in other:
            st = "only"
        elif sig(sec, c) != sig(*other[k]):
            st = "changed"
        else:
            st = "same"
        return {"key": c.get("key") or "", "name": " ".join(x for x in [c.get("brand"), c.get("model")] if x),
                "st": st, "confidence": c.get("confidence") or "", "source_name": c.get("source_name") or ""}

    sections = []
    for sec, label in archive.SECTIONS:
        la = [mark(k, s, c, ib) for k, (s, c) in ia.items() if s == sec]
        lb = [mark(k, s, c, ia) for k, (s, c) in ib.items() if s == sec]
        if la or lb:
            sections.append({"key": sec, "label": label, "a": la, "b": lb})
    changed = sum(1 for k in ia if k in ib and sig(*ia[k]) != sig(*ib[k]))
    counts = []
    for f, label in (("platform", "平台技術"), ("fab", "面板廠與世代線"), ("industry", "產業動態")):
        na, nb = len(snap.issue_by_date[a].get(f) or []), len(snap.issue_by_date[b].get(f) or [])
        counts.append({"label": label, "a": na, "b": nb})
    return {"a": a, "b": b, "same": False, "sections": sections, "counts": counts,
            "only_a": sum(1 for k in ia if k not in ib), "only_b": sum(1 for k in ib if k not in ia), "changed": changed}


# ---------------------------------------------------------------- Wave 2A：面板料號對照、料號反查、同系列前後代
# 124 同機型不同面板料號對照、152／I58 料號頁（用在哪些機型＋時間線）、159 規格升級幅度、158 今年與去年同系列

PANEL_OPT_FIELDS = [("panel_model", "面板料號"), ("panel_maker", "面板廠"), ("panel_tech", "面板技術"), ("size_inch", "尺寸"),
                    ("_res", "解析度"), ("refresh_hz", "刷新率"), ("sdr_nits", "SDR 亮度"), ("hdr_peak_nits", "HDR 峰值亮度"),
                    ("dci_p3_pct", "DCI-P3"), ("srgb_pct", "sRGB"), ("surface", "表面處理"), ("touch", "觸控"),
                    ("pwm_hz", "PWM 頻率"), ("_usd", "美元起價（約）")]
_PANEL_SEP = re.compile(r"[\s\-_‐‑‒–—―－]+")


def norm_panel(pm) -> str:
    """料號比對用：全形轉半形、轉大寫、去掉空白與各種連字號／底線。「ATNA60DL01-0」「atna60dl01 0」「ATNA60DL010」視為同一顆。"""
    import unicodedata
    return _PANEL_SEP.sub("", unicodedata.normalize("NFKC", str(pm or "")).upper())


def panel_kind(pm) -> dict:
    """料號種類說明（只讀 panel_decode）：EDID 識別碼、筆電品牌自己的 EDID 名稱，或一般面板廠料號（附料號推算的面板廠）。"""
    from . import panel_decode as pd
    if not norm_panel(pm):
        return {"kind": "", "note": ""}
    if pd.is_edid_code(pm):
        return {"kind": "edid", "note": "這是 EDID 識別碼：看得出面板廠，但不是面板料號，不同面板可能共用同一個代碼。"}
    if pd.laptop_vendor_panel_name(pm):
        return {"kind": "vendor", "note": "這是筆電品牌自己的 EDID 名稱，不是面板廠料號，看不出是哪家面板廠。"}
    d = pd.decode(pm) or {}
    return {"kind": "part", "note": f"依料號開頭推算是 {d['maker']} 的面板。" if d.get("maker") else ""}


def _opt_val(rec: PanelRecord, f: str) -> str:
    s = rec.spec
    if f == "_res":
        return f"{s.res_w}×{s.res_h}" if s.res_w and s.res_h else ""
    if f == "_usd":
        p = _price_usd(rec)
        return f"${p:,.0f}" if p else ""
    if f == "panel_maker":
        return s.panel_maker or ""  # 只用紀錄寫的面板廠，不用料號推算補
    v = getattr(s, f, None)
    if isinstance(v, bool):
        return "是" if v else "否"
    if isinstance(v, list):
        return "、".join(map(str, v))
    return str(_num(v)) if v not in (None, "", []) else ""


def same_model_recs(snap: "Snapshot", rec: PanelRecord) -> list[PanelRecord]:
    """同品牌、同機型名稱（不分大小寫）、不是 E 的其他紀錄（＝同機型的其他螢幕選配）。"""
    b, m = (rec.spec.brand or "").lower(), (rec.spec.model or "").lower()
    return sorted((r for r in snap.records.values() if r.key != rec.key and r.confidence != Confidence.E
                   and (r.spec.brand or "").lower() == b and (r.spec.model or "").lower() == m), key=lambda r: r.key)


def panel_options(snap: "Snapshot", rec: PanelRecord) -> dict:
    """124：同機型各螢幕選配並排（這款在第一欄），每列標出選配之間不一樣的規格。
    有值的選配之間數值不同＝「不同」；有的選配沒有資料＝「部分未知」（不當成相同，也不猜）。只有一顆料號時 only_one=True。"""
    recs = [rec] + same_model_recs(snap, rec)
    rows = []
    for f, label in PANEL_OPT_FIELDS:
        vals = [_opt_val(r, f) for r in recs]
        if not any(vals):
            continue
        known = {norm_panel(v) if f == "panel_model" else v for v in vals if v}
        rows.append({"f": f, "label": label, "vals": vals, "diff": len(known) > 1, "partial": "" in vals and len(recs) > 1})
    return {"cols": [{"k": r.key, "pm": r.spec.panel_model or "", "me": r.key == rec.key,
                      "name": " ".join(x for x in [(f'{_num(r.spec.size_inch)}"' if r.spec.size_inch else ""),
                                                   r.spec.panel_tech or "", _opt_val(r, "_res")] if x) or r.key}
                     for r in recs],
            "rows": rows, "only_one": len(recs) == 1, "ndiff": sum(1 for r in rows if r["diff"])}


def _panel_dates(snap: "Snapshot", rec: PanelRecord, want: str) -> dict:
    """I58：這款紀錄的日期。first_seen（第一次看到）、last_updated（最後更新）；事件裡面板料號改成這顆的時間（since）。
    只用資料裡有的，沒有就是空字串（頁面標「日期待補」）。"""
    since = ""
    for e in sorted(snap.events.get(rec.key, []) if getattr(snap, "events", None) else [], key=lambda e: e.get("iso", "")):
        ch = (e.get("raw") or {}).get("panel_model")
        if ch and norm_panel(ch[1]) == want and e.get("iso"):
            since = tw(e["iso"], "%Y-%m-%d")
            break
    return {"fs": tw(rec.first_seen, "%Y-%m-%d") if rec.first_seen else "",
            "lu": tw(rec.last_updated, "%Y-%m-%d") if rec.last_updated else "", "since": since}


# Wave 4A：10 料號已抽取的規格、192 欄位缺漏率、153 新料號追蹤
PANEL_SPEC_FIELDS = [("panel_maker", "面板廠"), ("panel_tech", "面板技術"), ("size_inch", "尺寸（吋）"), ("_res", "解析度"),
                     ("refresh_hz", "刷新率 Hz"), ("sdr_nits", "SDR 亮度 nits"), ("hdr_peak_nits", "HDR 峰值亮度 nits"),
                     ("dci_p3_pct", "DCI-P3 %"), ("srgb_pct", "sRGB %"), ("adobe_rgb_pct", "Adobe RGB %"), ("ntsc_pct", "NTSC %"),
                     ("contrast", "對比"), ("response_ms", "反應時間 ms"), ("surface", "表面處理"), ("touch", "觸控"),
                     ("dimming", "調光方式"), ("pwm_hz", "PWM 頻率"), ("backplane", "背板"), ("color_depth_desc", "色深"),
                     ("vrr_range", "可變刷新範圍")]


def panel_specs(recs: list[PanelRecord]) -> list[dict]:
    """10：這個料號已抽取的規格。只用紀錄裡實際寫出的值（面板廠也只用紀錄寫的，不用料號推算補）；
    不同機型寫法不同時逐一列出、附上寫這個值的機型，不合併、不猜。沒有任何值回傳空清單。"""
    out = []
    for f, label in PANEL_SPEC_FIELDS:
        vals: dict[str, list[str]] = {}
        for r in recs:
            v = _opt_val(r, f)
            if v:
                who = f"{r.spec.brand or ''} {r.spec.model or ''}".strip() or r.key
                lst = vals.setdefault(v, [])
                if who not in lst:
                    lst.append(who)
        if vals:
            out.append({"f": f, "label": label, "vals": [{"v": v, "who": w} for v, w in vals.items()],
                        "diff": len(vals) > 1})
    return out


def new_panel_parts(snap: "Snapshot", limit: int = 50) -> dict:
    """153：每個面板料號（正規化後相同算一顆）取最早出現的日期（同 _panel_dates：有「料號改成這顆」的變更紀錄用那天，
    否則用 first_seen），由新到舊排；沒有日期的另列「日期待補」，不排進時間序。不含 E、EDID 識別碼、筆電品牌 EDID 名稱。
    面板廠：紀錄寫的（統一名稱）優先，沒寫才用料號推算並標 inferred。"""
    from . import panel_decode as pd
    groups: dict[str, dict] = {}
    for r in snap.records.values():
        pm = (r.spec.panel_model or "").strip()
        n = norm_panel(pm)
        if r.confidence == Confidence.E or not n or pd.is_edid_code(pm) or pd.laptop_vendor_panel_name(pm):
            continue
        d = _panel_dates(snap, r, n)
        date = d["since"] or d["fs"]
        g = groups.setdefault(n, {"norm": n, "pm": pm, "dates": [], "makers": set(), "models": set()})
        if date:
            g["dates"].append(date)
        if r.spec.panel_maker:
            g["makers"].add(pd.canonical_maker(r.spec.panel_maker))
        g["models"].add(((r.spec.brand or "").lower(), (r.spec.model or "").lower()))
    dated, undated = [], []
    for g in groups.values():
        if g["makers"]:
            maker, inferred = "、".join(sorted(g["makers"])), False
        else:
            dec = pd.decode(g["pm"]) or {}
            maker, inferred = dec.get("maker") or "", bool(dec.get("maker"))
        row = {"pm": g["pm"], "norm": g["norm"], "maker": maker, "inferred": inferred, "models": len(g["models"]),
               "date": min(g["dates"]) if g["dates"] else ""}
        (dated if row["date"] else undated).append(row)
    dated.sort(key=lambda x: (x["date"], x["norm"]), reverse=True)
    undated.sort(key=lambda x: x["norm"])
    return {"dated": dated[:limit], "n_dated": len(dated), "undated": undated, "limit": limit}


def panel_usage(snap: "Snapshot", p: str) -> dict:
    """152／I58：由面板料號反查使用的機型（正規化後完全相同才算），依時間排（第一次看到早的在前）；
    沒有日期的列排最後、標「日期待補」。不含 E。"""
    want = norm_panel(p)
    out = {"q": (p or "").strip(), "norm": want, "rows": [], "kind": panel_kind(p), "spellings": [], "specs": []}
    try:  # 192／153：未輸入料號也顯示；一項壞掉不影響查料號
        out["gaps"] = analytics.field_gap_rates([r for r in snap.records.values() if r.confidence != Confidence.E])
    except Exception as exc:
        log.warning("欄位缺漏率失敗：%s", exc)
        out["gaps"] = None
    try:
        out["new_parts"] = new_panel_parts(snap)
    except Exception as exc:
        log.warning("新料號清單失敗：%s", exc)
        out["new_parts"] = None
    if not want:
        return out
    rows, spell, hits = [], set(), []
    for r in snap.records.values():
        if r.confidence == Confidence.E or norm_panel(r.spec.panel_model) != want:
            continue
        hits.append(r)
        spell.add(r.spec.panel_model.strip())
        row = model_row(r)
        row.update(_panel_dates(snap, r, want))
        row["date"] = row["since"] or row["fs"]
        row["conf"] = r.confidence.label
        rows.append(row)
    rows.sort(key=lambda x: (x["date"] == "", x["date"], x["b"].lower(), x["m"].lower(), x["k"]))
    out["rows"] = rows
    out["specs"] = panel_specs(sorted(hits, key=lambda r: r.key))
    out["spellings"] = sorted(spell)
    out["models"] = len({(x["b"].lower(), x["m"].lower()) for x in rows})
    return out


# 159／158：同系列前後代。資料裡沒有「系列／世代」欄位，用保守規則：同品牌、機型名稱去掉世代標記後相同。
# 世代標記只認兩種：4 位數年份（2019～2039，例如「Zenbook 14 (2026)」）、Gen 數字（「Gen 3」「3rd Gen」「第 3 代」）。
# 名稱看不出世代的不配對（不用上市時間或第一次看到去猜，也不重切世代）。
SERIES_RULE = ("同系列判斷：同品牌、機型名稱拿掉世代標記後相同。世代標記只認名稱裡的年份（例如 2025、2026）"
               "或「Gen 數字／第幾代」；名稱看不出世代的機型不做前後代比較。")
_GEN_YEAR = re.compile(r"(?<![0-9A-Za-z])(20[1-3]\d)(?![0-9A-Za-z])")
_GEN_NUM = re.compile(r"(?i)(?<![0-9A-Za-z])(?:gen\s*(\d{1,2})|(\d{1,2})\s*(?:st|nd|rd|th)\s*gen|第\s*(\d{1,2})\s*代)(?![0-9A-Za-z])")
SERIES_DELTA = [("size_inch", "尺寸", "吋"), ("res_w", "水平解析度", "px"), ("res_h", "垂直解析度", "px"),
                ("refresh_hz", "刷新率", "Hz"), ("sdr_nits", "SDR 亮度", "nits"), ("hdr_peak_nits", "HDR 峰值亮度", "nits"),
                ("dci_p3_pct", "DCI-P3", "%"), ("srgb_pct", "sRGB", "%"), ("pwm_hz", "PWM 頻率", "Hz"),
                ("response_ms", "反應時間", "ms"), ("_usd", "美元起價（約）", "US$")]
SERIES_TEXT = [("panel_tech", "面板技術"), ("panel_maker", "面板廠"), ("panel_model", "面板料號")]


def series_of(rec: PanelRecord) -> dict | None:
    """機型 → {"key": 系列比對鍵, "name": 系列名, "gen": 世代數字, "kind": "year"|"gen", "label": "2026 款"|"第 3 代"}；
    名稱看不出世代回傳 None。年份與 Gen 同時出現、或出現兩個以上年份時不判斷（回傳 None）。"""
    model = rec.spec.model or ""
    years = _GEN_YEAR.findall(model)
    gens = [next(g for g in m.groups() if g) for m in _GEN_NUM.finditer(model)]
    if len(years) + len(gens) != 1:
        return None
    if years:
        kind, gen, rest = "year", int(years[0]), _GEN_YEAR.sub(" ", model)
    else:
        kind, gen, rest = "gen", int(gens[0]), _GEN_NUM.sub(" ", model)
    name = re.sub(r"\s+", " ", re.sub(r"[（()）\[\]]", " ", rest)).strip(" -–,")
    if not name:
        return None
    return {"key": f"{(rec.spec.brand or '').strip().lower()}|{name.lower()}|{kind}", "name": name, "gen": gen, "kind": kind,
            "label": f"{gen} 款" if kind == "year" else f"第 {gen} 代"}


def _delta_val(rec: PanelRecord, f: str):
    if f == "_usd":
        return _price_usd(rec)
    v = getattr(rec.spec, f, None)  # 只用紀錄裡的規格欄位，不用推算的尺寸、解析度
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def gen_delta(old: PanelRecord, new: PanelRecord) -> list[dict]:
    """159：兩代規格差值（新減舊）。兩邊都有數字才算差值；任一邊缺就寫「資料不足」，不估算。文字欄位只說相同或改變。"""
    rows = []
    for f, label, unit in SERIES_DELTA:
        a, b = _delta_val(old, f), _delta_val(new, f)
        if a is None and b is None:
            continue
        if a is None or b is None:
            d, cls = "資料不足", "na"
        else:
            diff = b - a
            if diff == 0:
                d, cls = "相同", "same"
            else:
                pct = f"（{diff / a * 100:+.0f}%）" if a else ""
                d = (f"{'+' if diff > 0 else '−'}US${abs(diff):,.0f}{pct}" if f == "_usd"
                     else f"{'+' if diff > 0 else '−'}{_num(round(abs(diff), 2))} {unit}{pct}")
                cls = "up" if (diff > 0) != (f in LOWER_BETTER or f == "response_ms") else "down"
                if f in ("size_inch", "_usd"):
                    cls = "chg"  # 尺寸、價格沒有好壞
        rows.append({"label": label, "old": _opt_val(old, f) if f == "_usd" else (_num(a) if a is not None else ""),
                     "new": _opt_val(new, f) if f == "_usd" else (_num(b) if b is not None else ""), "d": d, "cls": cls})
    for f, label in SERIES_TEXT:
        a, b = (getattr(old.spec, f, None) or "").strip(), (getattr(new.spec, f, None) or "").strip()
        if not a and not b:
            continue
        same = (norm_panel(a) == norm_panel(b)) if f == "panel_model" else (a.lower() == b.lower())
        rows.append({"label": label, "old": a, "new": b, "d": "資料不足" if not a or not b else ("相同" if same else "改變"),
                     "cls": "na" if not a or not b else ("same" if same else "chg")})
    return rows


def _pick_in_gen(cands: list[PanelRecord], rec: PanelRecord) -> PanelRecord:
    """同一代有多個螢幕選配時，挑最接近這款的：同尺寸、同面板技術優先，再看規格完整度。"""
    def score(r):
        known, total = analytics.completeness(r)
        return (r.spec.size_inch != rec.spec.size_inch, (r.spec.panel_tech or "").lower() != (rec.spec.panel_tech or "").lower(),
                -(known / total if total else 0), r.key)
    return sorted(cands, key=score)[0]


def series_compare(snap: "Snapshot", rec: PanelRecord) -> dict:
    """158／159：這款的上一代、下一代（同系列、世代數字最接近的一代）。缺一代就在 missing 寫明缺哪一代，不假裝有比較。"""
    me = series_of(rec)
    out = {"rule": SERIES_RULE, "me": me, "pairs": [], "missing": []}
    if not me:
        return out
    gens: dict[int, list[PanelRecord]] = {}
    for r in snap.records.values():
        if r.confidence == Confidence.E:
            continue
        s = series_of(r)
        if s and s["key"] == me["key"] and s["gen"] != me["gen"]:
            gens.setdefault(s["gen"], []).append(r)
    older = [g for g in gens if g < me["gen"]]
    newer = [g for g in gens if g > me["gen"]]
    unit = (lambda g: f"{g} 款") if me["kind"] == "year" else (lambda g: f"第 {g} 代")
    if older:
        g = max(older)
        o = _pick_in_gen(gens[g], rec)
        gap = me["gen"] - g
        out["pairs"].append({"title": f"{unit(g)} → {unit(me['gen'])}", "old": o, "new": rec, "old_label": unit(g),
                             "new_label": unit(me["gen"]), "rows": gen_delta(o, rec), "options": len(gens[g]),
                             "gap": f"中間缺 {unit(me['gen'] - 1)}" if gap == 2 else (f"中間缺 {gap - 1} 代" if gap > 2 else "")})
    else:
        out["missing"].append(f"缺少上一代（{unit(me['gen'] - 1)}）：資料裡沒有同系列更早的機型，不做比較。")
    if newer:
        g = min(newer)
        n = _pick_in_gen(gens[g], rec)
        gap = g - me["gen"]
        out["pairs"].append({"title": f"{unit(me['gen'])} → {unit(g)}", "old": rec, "new": n, "old_label": unit(me["gen"]),
                             "new_label": unit(g), "rows": gen_delta(rec, n), "options": len(gens[g]),
                             "gap": f"中間缺 {unit(me['gen'] + 1)}" if gap == 2 else (f"中間缺 {gap - 1} 代" if gap > 2 else "")})
    else:
        out["missing"].append(f"缺少下一代（{unit(me['gen'] + 1)}）：資料裡還沒有同系列較新的機型。")
    return out


def compare_series(recs: list[PanelRecord]) -> dict | None:
    """並排比較頁：剛好 2 款、同系列、不同世代時，附舊→新的規格差值（159／158）；其他情況回傳 None。"""
    if len(recs) != 2:
        return None
    a, b = series_of(recs[0]), series_of(recs[1])
    if not a or not b or a["key"] != b["key"] or a["gen"] == b["gen"]:
        return None
    (old, so), (new, sn) = sorted([(recs[0], a), (recs[1], b)], key=lambda x: x[1]["gen"])
    return {"old_label": so["label"], "new_label": sn["label"], "name": sn["name"], "rows": gen_delta(old, new), "rule": SERIES_RULE}


# 怎麼用頁的名詞解釋（166）與縮寫對照（167）。只寫一般公認的定義；各家量法不同的地方直接講。
GLOSSARY = analytics.TERMS  # DI-111：和信、Excel 同一份（以前這裡另寫一份）
ABBREV = [
    ("OLED", "Organic Light-Emitting Diode", "有機發光二極體"),
    ("LCD", "Liquid Crystal Display", "液晶顯示器"),
    ("IPS", "In-Plane Switching", "平面轉換（一種液晶排列）"),
    ("TFT", "Thin-Film Transistor", "薄膜電晶體"),
    ("LTPS", "Low-Temperature Polycrystalline Silicon", "低溫多晶矽"),
    ("LTPO", "Low-Temperature Polycrystalline Oxide", "低溫多晶氧化物"),
    ("IGZO", "Indium Gallium Zinc Oxide", "銦鎵鋅氧化物"),
    ("HDR／SDR", "High／Standard Dynamic Range", "高／標準動態範圍"),
    ("VRR", "Variable Refresh Rate", "可變刷新率"),
    ("PWM", "Pulse-Width Modulation", "脈寬調變"),
    ("PPI", "Pixels Per Inch", "每英吋像素數"),
    ("EDID", "Extended Display Identification Data", "延伸顯示識別資料"),
    ("eDP", "Embedded DisplayPort", "筆電內建螢幕用的 DisplayPort 介面"),
    ("VESA", "Video Electronics Standards Association", "視訊電子標準協會（制定 DisplayPort、DisplayHDR）"),
    ("FHD", "Full HD", "1920×1080"),
    ("WUXGA", "Widescreen Ultra Extended Graphics Array", "1920×1200"),
    ("QHD", "Quad HD", "2560×1440"),
    ("WQXGA", "Wide Quad Extended Graphics Array", "2560×1600"),
    ("UHD（4K）", "Ultra HD", "3840×2160"),
    ("BOE", "", "京東方（面板廠）"),
    ("AUO", "", "友達光電（面板廠）"),
    ("CSOT", "TCL China Star Optoelectronics Technology", "TCL 華星光電（面板廠）"),
    ("SDC", "Samsung Display", "三星顯示器（面板廠）"),
    ("LGD", "LG Display", "樂金顯示器（面板廠）"),
    ("RFI", "Request for Information", "向供應商詢問資訊的問題清單"),
]


RANK_METRICS = [
    ("refresh_hz", "刷新率", "Hz", True), ("sdr_nits", "SDR 亮度", "nits", True), ("hdr_peak_nits", "HDR 峰值亮度", "nits", True),
    ("dci_p3_pct", "DCI-P3", "%", True), ("ppi", "像素密度", "PPI", True), ("response_ms", "反應時間", "ms", False),
    ("pwm_hz", "PWM 頻率", "Hz", True), ("usd", "美元起價（低到高）", "US$", False),
    ("contrast", "對比（高到低）", ":1", True), ("delta_e", "色準 ΔE（越小越準）", "", False),
]
RANK_SIZES = {"": ("全部尺寸", 0, 99), "13": ("13–14.9 吋", 13, 14.95), "15": ("15–16.9 吋", 15, 16.95), "17": ("17 吋以上", 17, 99),
              "12": ("13 吋以下", 0, 12.95)}
RANK_TOP = 30


def contrast_ratio(v) -> float | None:
    """對比欄位是文字（「1,000,000:1」「1.000:1」「700 : 1 (Typ.)」「1,500：1」「800」）→ 數字；看不懂或「∞:1」回傳 None。
    「1.000」「1.200」這種點後剛好三位、沒有其他小數的當千分位。冒號後面不是 1 的不算（例如寫反了）。"""
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v) if v >= 100 else None
    s = str(v).replace("：", ":")
    head, sep, tail = s.partition(":")
    if sep and not re.match(r"\s*1(?![\d.,])", tail):
        return None
    m = re.search(r"\d[\d,.]*", head)
    if not m:
        return None
    t = m.group(0).rstrip(".,")
    if re.fullmatch(r"\d{1,3}(\.\d{3})+", t):
        t = t.replace(".", "")
    t = t.replace(",", "")
    try:
        x = float(t)
    except ValueError:
        return None
    return x if x >= 100 else None


def analysis_custom(snap: "Snapshot", q: dict, today=None) -> dict:
    """I36／I37／157：分析頁上依網址參數即時算的部分（期間 p 或 from/to、交叉 r/c、品牌 b）。"""
    recs = list(snap.records.values())
    per = analytics.parse_period(q.get("p", ""), q.get("from", "")[:10], q.get("to", "")[:10],
                                 today=today or datetime.now(TZ).date())
    rname, cname, brand = q.get("r", "")[:20], q.get("c", "")[:20], q.get("b", "")[:60].strip()
    try:
        stats = analytics.period_stats(recs, per["start"], per["end"])
    except Exception as exc:
        log.warning("自訂期間統計失敗：%s", exc)
        stats = {"empty": True, "n": 0}
    try:
        cx = analytics.custom_crosstab(recs, rname, cname, per["start"], per["end"])
    except Exception as exc:
        log.warning("自訂交叉失敗：%s", exc)
        cx = {"error": "這組交叉算不出來。"}
    try:
        bs = analytics.brand_series(recs, brand, per["start"], per["end"])
        brands = analytics.brand_list(recs)
    except Exception as exc:
        log.warning("品牌系列對照失敗：%s", exc)
        bs, brands = None, []
    return {"per": per, "stats": stats, "cx": cx, "r": rname, "c": cname, "b": brand, "brands": brands,
            "bs": bs, "dims": analytics.DIM_NAMES, "periods": analytics.PERIOD_CHOICES,
            "pfrom": per["start"].isoformat() if per["start"] and not per["p"] else "",
            "pto": per["end"].isoformat() if per["end"] and not per["p"] else ""}


def _rec_size(rec: PanelRecord):
    return rec.size_corrected or rec.spec.size_inch or rec.size_inferred or None


def size_res_options(snap: "Snapshot", rumor: bool = False) -> dict:
    """162：排行榜下方「同尺寸同解析度」的選單——資料裡出現過的尺寸（到 0.1 吋）與解析度。"""
    sizes, res = Counter(), Counter()
    for rec in snap.records.values():
        if rec.confidence == Confidence.E or (rec.confidence == Confidence.D and not rumor):
            continue
        sz = _rec_size(rec)
        w, h = _res_of(rec)
        if sz:
            sizes[f"{round(sz, 1):g}"] += 1
        if w and h:
            res[f"{w}x{h}"] += 1
    return {"sizes": sorted(sizes, key=float),
            "res": sorted(res, key=lambda x: (int(x.split("x")[0]) * int(x.split("x")[1]), x))}


def size_res_table(snap: "Snapshot", size: str, res: str, rumor: bool = False) -> dict | None:
    """162：指定尺寸（±0.05 吋）與解析度（寬x高）後，列出全部符合的機型並排對照；沒選回傳 None，選錯或查無在 error 寫明。"""
    if not size and not res:
        return None
    try:
        sz = float(size)
        w, h = (int(x) for x in res.lower().replace("×", "x").split("x"))
    except (TypeError, ValueError):
        return {"error": "尺寸和解析度都要選。", "rows": []}
    rows = []
    for rec in snap.records.values():
        if rec.confidence == Confidence.E or (rec.confidence == Confidence.D and not rumor):
            continue
        rs = _rec_size(rec)
        if not rs or abs(rs - sz) > 0.05 or _res_of(rec) != (w, h):
            continue
        r = model_row(rec)
        r.update(ppi=round(rec.ppi) if rec.ppi else None, rt=rec.spec.response_ms, pwm=rec.spec.pwm_hz)
        rows.append(r)
    rows.sort(key=lambda r: ((r["b"] or "").lower(), (r["m"] or "").lower(), r["k"]))
    label = f'{sz:g} 吋 {w}×{h}'
    if not rows:
        return {"error": f"沒有 {label} 的機型。", "rows": [], "label": label}
    return {"rows": rows, "label": label, "error": ""}


def rank_rows(snap: "Snapshot", metric: str, size: str = "", tech: str = "", rumor: bool = False) -> list[dict]:
    """排行榜：同一個數值由好到壞，前 RANK_TOP 款。預設不含 D 傳聞；同值時最近更新的在前。"""
    m = next((x for x in RANK_METRICS if x[0] == metric), RANK_METRICS[0])
    lo, hi = RANK_SIZES.get(size, RANK_SIZES[""])[1:]
    out = []
    for rec in snap.records.values():
        if rec.confidence == Confidence.E or (rec.confidence == Confidence.D and not rumor):
            continue
        sz = rec.spec.size_inch or rec.size_inferred or 0
        if size and not (lo <= sz <= hi):
            continue
        t = rec.spec.panel_tech or ""
        if tech == "OLED" and "OLED" not in t.upper():
            continue
        if tech == "LCD" and ("OLED" in t.upper() or not t):
            continue
        if m[0] == "ppi":
            v = rec.ppi
        elif m[0] == "usd":
            v = _price_usd(rec)
        elif m[0] == "contrast":
            v = contrast_ratio(rec.spec.contrast)
        else:
            v = getattr(rec.spec, m[0], None)
        if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0:
            out.append((v, rec))
    out.sort(key=lambda x: (-x[0] if m[3] else x[0], -(x[1].last_updated.timestamp() if x[1].last_updated else 0)))
    rows, place, prev = [], 0, None
    for i, (v, rec) in enumerate(out[:RANK_TOP]):
        if v != prev:
            place, prev = i + 1, v
        r = model_row(rec)
        r.update(place=place, v=f"{v:,.0f}" if m[0] == "contrast" else _num(round(v, 2 if m[0] == "delta_e" else 1)), unit=m[2])
        rows.append(r)
    return rows


# ---------------------------------------------------------------- 規格與價格時間軸

TIMELINE_W, TIMELINE_H = 160, 36


def field_timeline(events: list[dict]) -> list[dict]:
    """機型的事件 → 每個變過的欄位一列：依時間排的數值（第一個是第一次變更前的值）。
    數值欄位有兩個以上數字時附一條小折線（SVG 座標，伺服器算好，不用 inline script）。"""
    hist: dict[str, list[dict]] = {}
    for e in sorted(events, key=lambda e: e.get("iso", "")):
        for f, (old, new) in (e.get("raw") or {}).items():
            pts = hist.setdefault(f, [])
            if not pts:
                pts.append({"at": "之前", "v": old})
            pts.append({"at": e["at"][:10], "v": new})
    out = []
    for f, pts in hist.items():
        label = report.FIELD_LABELS.get(f, f)
        nums = [p["v"] for p in pts if isinstance(p["v"], (int, float)) and not isinstance(p["v"], bool)]
        spark = ""
        if len(nums) >= 2:
            lo, hi = min(nums), max(nums)
            span = (hi - lo) or 1
            step = TIMELINE_W / (len(nums) - 1)
            spark = " ".join(f"{i * step:.1f},{TIMELINE_H - 4 - (v - lo) / span * (TIMELINE_H - 8):.1f}" for i, v in enumerate(nums))
        out.append({"f": f, "label": label, "points": [{"at": p["at"], "v": report._fmt(p["v"]) or "—"} for p in pts],
                    "spark": spark, "lo": _num(min(nums)) if nums else "", "hi": _num(max(nums)) if nums else ""})
    order = {f: i for i, f in enumerate(report.FIELD_LABELS)}
    out.sort(key=lambda r: (r["f"] not in ("price", "sdr_nits", "hdr_peak_nits", "refresh_hz"), order.get(r["f"], 999)))
    return out


# ---------------------------------------------------------------- 本期 3 個重點


def issue_top3(snap: "Snapshot", d: str, watched=()) -> list[dict]:
    """一期週報的 3 個重點（程式挑，不經 AI）：你關注的機型（這期有傳聞證實、新機、規格更新）→ 傳聞證實 →
    新機最高刷新率、最亮、最高 PPI → 首見面板技術 → 面板廠、平台。
    每個重點：title、detail、link、watch（是不是關注的機型）。同一款只出現一次。
    watched：關注清單的 key；被合併或改名的用 resolve_key 換成現在那一筆再比。"""
    iss = snap.issue_by_date.get(d)
    if not iss:
        return []
    out: list[dict] = []
    used: set[str] = set()
    wset: set[str] = set()
    for k in watched or ():
        wset.add(k)
        if k not in snap.records:
            alt = resolve_key(snap, k)
            if len(alt) == 1:
                wset.add(alt[0])

    def add(title, detail, link, key=""):
        if len(out) < 3 and (not key or key not in used):
            out.append({"title": title, "detail": detail, "link": link, "watch": bool(key) and key in wset})
            used.add(key)

    def mlink(k):
        return "/model?k=" + quote(k, safe="")

    sec = iss["sections"]
    if wset:  # I2：關注的機型排最前面
        for kind, label in (("rumor_confirmed", "傳聞證實"), ("new", "新機"), ("updated", "規格更新")):
            for c in sec.get(kind) or []:
                if c.get("key") in wset:
                    add(f"關注的機型{label}：{c['brand']} {c['model']}", c["screen"], mlink(c["key"]), c["key"])
    rc = sec.get("rumor_confirmed") or []
    if rc:
        c = rc[0]
        more = f" 等 {len(rc)} 款" if len(rc) > 1 else ""
        add(f"傳聞證實：{c['brand']} {c['model']}{more}", c["screen"], mlink(c["key"]), c["key"])
    new = [(c, snap.records[c["key"]]) for c in sec.get("new") or [] if c.get("key") in snap.records]
    picks = [
        ("最高刷新率", lambda r: r.spec.refresh_hz, lambda v: f"{v:g}Hz"),
        ("最亮", lambda r: analytics._brightness(r.spec), lambda v: f"{v:g} nits"),
        ("像素密度最高", lambda r: r.ppi, lambda v: f"{v:g} PPI"),
    ]
    for label, get, fmt in picks:
        vals = [(get(r), c) for c, r in new if get(r)]
        if vals:
            v, c = max(vals, key=lambda x: x[0])
            detail = c["screen"] if fmt(v) in c["screen"] else "・".join(x for x in [fmt(v), c["screen"]] if x)
            add(f"新機{label}：{c['brand']} {c['model']}", detail, mlink(c["key"]), c["key"])
    techs: dict[str, dict] = {}
    for c, r in new:
        if r.spec.panel_tech:
            techs.setdefault(r.spec.panel_tech, c)
    if new and len(out) < 3:
        n = len(new)
        top = ", ".join(f"{t} {sum(1 for _, r in new if r.spec.panel_tech == t)}" for t in list(techs)[:3])
        add(f"新機 {n} 款", top or "技術未知", f"/issue/{d}", "_count")
    for r in iss["fab"][:1]:
        add(f"面板廠：{r['maker']} {r['site']}".strip(), r["summary"][:80], f"/issue/{d}#fab", "_fab")
    for r in iss["platform"][:1]:
        add(f"平台：{r['vendor']} {r['tech']}".strip(), r["summary"][:80], f"/issue/{d}#platform", "_platform")
    upd = sec.get("updated") or []
    if upd:
        add(f"規格更新 {len(upd)} 款", "、".join(f"{c['brand']} {c['model']}" for c in upd[:3]), f"/issue/{d}#updated", "_upd")
    return out


# ---------------------------------------------------------------- 1.13.0：行事曆、RSS、健康一句話、同價位


def launch_range(lp: str | None):
    """文章寫的上市時間 → (開始日, 結束日（不含）, 文字)。只認「YYYY-MM」與「YYYY Qn」（Qn YYYY 也可）；只有年份的不算。"""
    from datetime import date
    s = (lp or "").strip()
    m = re.search(r"(20\d\d)\D{0,3}[Qq]([1-4])", s) or re.search(r"[Qq]([1-4])\D{0,3}(20\d\d)", s)
    if m:
        y, q = (int(m.group(1)), int(m.group(2))) if m.group(1).startswith("20") else (int(m.group(2)), int(m.group(1)))
        start = date(y, 3 * (q - 1) + 1, 1)
        end = date(y + 1, 1, 1) if q == 4 else date(y, 3 * q + 1, 1)
        return start, end, f"{y} Q{q}"
    m = re.search(r"(20\d\d)[-/年.\s]*(\d{1,2})(?!\d)", s)
    if m and 1 <= int(m.group(2)) <= 12:
        y, mo = int(m.group(1)), int(m.group(2))
        start = date(y, mo, 1)
        end = date(y + 1, 1, 1) if mo == 12 else date(y, mo + 1, 1)
        return start, end, f"{y}-{mo:02d}"
    return None


def _ics_text(s: str) -> str:
    """iCalendar 文字跳脫（RFC 5545 3.3.11）：\\ ; , 換行。"""
    return (s or "").replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\r", "").replace("\n", "\\n")


def _ics_fold(line: str) -> str:
    """一行超過 75 個位元組就折行（續行以一個空白開頭），不切斷中文字。"""
    out, cur = [], b""
    for ch in line:
        b = ch.encode("utf-8")
        if len(cur) + len(b) > (75 if not out else 74):
            out.append(cur.decode("utf-8"))
            cur = b""
        cur += b
    out.append(cur.decode("utf-8"))
    return "\r\n ".join(out)


def launch_ics(snap: "Snapshot", now: datetime | None = None) -> str:
    """146：文章寫明上市月份或季度的機型 → .ics 全天事件（月份＝整個月、季度＝整季）。
    不含 E；D 傳聞的標題前加「傳聞」。UID 由機型 key 雜湊而來，重新匯入不會重複。"""
    now = now or now_utc()
    stamp = now.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//panel-radar//web " + WEB_VERSION + "//ZH-TW",
             "CALSCALE:GREGORIAN", "METHOD:PUBLISH", "X-WR-CALNAME:" + _ics_text("面板雷達：機型上市時間")]
    items = []
    for rec in snap.records.values():
        if rec.confidence == Confidence.E:
            continue
        r = launch_range(rec.spec.launch_period)
        if not r:
            continue
        items.append((r, rec))
    items.sort(key=lambda x: (x[0][0], (x[1].spec.brand or "").lower(), (x[1].spec.model or "").lower(), x[1].key))
    for (start, end, label), rec in items:
        s = rec.spec
        name = " ".join(x for x in [s.brand, s.model] if x) or rec.key
        screen = " ".join(x for x in [f'{_num(s.size_inch or rec.size_inferred)}"' if (s.size_inch or rec.size_inferred) else "",
                                       s.panel_tech or "", f"{s.res_w}×{s.res_h}" if s.res_w and s.res_h else "",
                                       f"{_num(s.refresh_hz)}Hz" if s.refresh_hz else ""] if x)
        title = ("傳聞：" if rec.confidence == Confidence.D else "") + name + " 上市"
        desc = f"上市時間（文章寫的）：{label}；可信度 {rec.confidence.value}" + (f"；螢幕 {screen}" if screen else "")
        uid = hashlib.sha256(rec.key.encode("utf-8")).hexdigest()[:24] + "@panel-radar"
        lines += ["BEGIN:VEVENT", "UID:" + uid, "DTSTAMP:" + stamp,
                  "DTSTART;VALUE=DATE:" + start.strftime("%Y%m%d"), "DTEND;VALUE=DATE:" + end.strftime("%Y%m%d"),
                  "SUMMARY:" + _ics_text(title), "DESCRIPTION:" + _ics_text(desc), "TRANSP:TRANSPARENT", "END:VEVENT"]
    lines.append("END:VCALENDAR")
    return "\r\n".join(_ics_fold(x) for x in lines) + "\r\n"


# ---------------------------------------------------------------- Wave 4B：時程表（47）、面板量產時程（165）、草稿與大綱（I67／I68）

def launch_timeline(snap: "Snapshot") -> dict:
    """47：用 launch_period（launch_range 只認 YYYY-MM 與 YYYY Qn）排出時程表，依期間開始日由早到晚。
    不含待確認（E）。沒寫的算「無時程」，寫了但解不出的算「時程寫法無法解析」，兩者都不列入表。"""
    items, none, unparsed = [], 0, 0
    for rec in snap.records.values():
        if rec.confidence == Confidence.E:
            continue
        raw = (rec.spec.launch_period or "").strip()
        r = launch_range(raw) if raw else None
        if not raw:
            none += 1
            continue
        if not r:
            unparsed += 1
            continue
        s = rec.spec
        size = s.size_inch or rec.size_inferred
        items.append({"start": r[0], "end": r[1], "label": r[2], "raw": raw, "k": rec.key, "b": s.brand or "", "m": s.model or "",
                      "screen": " ".join(x for x in [f'{_num(size)}"' if size else "", s.panel_tech or "",
                                                      f"{s.res_w}×{s.res_h}" if s.res_w and s.res_h else ""] if x),
                      "c": rec.confidence.value, "rumor": rec.confidence == Confidence.D})
    items.sort(key=lambda x: (x["start"], x["end"], x["b"].lower(), x["m"].lower(), x["k"]))
    groups: list[dict] = []
    for it in items:
        if not groups or groups[-1]["label"] != it["label"]:
            groups.append({"label": it["label"], "start": it["start"], "rows": []})
        groups[-1]["rows"].append(it)
    return {"rows": items, "groups": groups, "none": none, "unparsed": unparsed}


FAB_MASS = report.FAB_STATUS["mass_production"]


def fab_schedule(snap: "Snapshot") -> dict:
    """165：各期週報的產線事件（issue["fab"]）→ 面板廠、廠區、狀態、摘要、出現期別。
    狀態只照資料裡寫的（已是 FAB_STATUS 中文）；沒寫狀態的留空。不推定日期、不從摘要猜日期；「期別」是出現在哪幾期週報。
    同一面板廠、廠區、狀態、摘要在多期出現時合併成一列。量產（mass_production）另外標出。"""
    merged: dict[tuple, dict] = {}
    for d in sorted(snap.issue_by_date):
        for r in snap.issue_by_date[d].get("fab") or []:
            st = r.get("status") or ""
            k = (r.get("maker") or "", r.get("site") or "", st, r.get("summary") or "")
            row = merged.setdefault(k, {"maker": k[0], "site": k[1], "gen": r.get("gen") or "", "tech": r.get("tech") or "",
                                        "status": st, "summary": k[3], "mass": st == FAB_MASS, "dates": []})
            if d not in row["dates"]:
                row["dates"].append(d)
    rows = sorted(merged.values(), key=lambda r: (r["dates"][0], r["maker"].lower(), r["site"].lower()))
    return {"rows": rows, "mass": [r for r in rows if r["mass"]], "no_status": sum(1 for r in rows if not r["status"])}


def outline_topics(snap: "Snapshot") -> list[dict]:
    """I68 可選的主題：品牌、面板技術、面板廠（來自現有機型，不含 E）、各期週報。"""
    brands, techs, makers = Counter(), Counter(), Counter()
    for rec in snap.records.values():
        if rec.confidence == Confidence.E:
            continue
        if rec.spec.brand:
            brands[rec.spec.brand] += 1
        if rec.spec.panel_tech:
            techs[rec.spec.panel_tech] += 1
        if rec.maker:
            makers[rec.maker] += 1

    def opts(kind, c):
        return [{"v": f"{kind}:{name}", "label": f"{name}（{n}）"} for name, n in sorted(c.items(), key=lambda x: (-x[1], x[0].lower()))]
    return [{"kind": "brand", "label": "品牌", "opts": opts("brand", brands)},
            {"kind": "tech", "label": "面板技術", "opts": opts("tech", techs)},
            {"kind": "maker", "label": "面板廠", "opts": opts("maker", makers)},
            {"kind": "issue", "label": "某一期", "opts": [{"v": "issue:" + i["date"], "label": i["date"] + " 期"} for i in snap.issues]}]


OUTLINE_KINDS = {"brand": "品牌", "tech": "面板技術", "maker": "面板廠", "issue": "週報"}


def topic_outline_text(snap: "Snapshot", topic: str) -> str:
    """I68：「種類:值」→ report.topic_outline 的大綱文字。認不得的主題或沒有機型的一律寫「無資料」。"""
    kind, _, val = (topic or "").partition(":")
    val = val.strip()[:80]
    if kind not in OUTLINE_KINDS or not val:
        return report.topic_outline(f"{OUTLINE_KINDS.get(kind, '主題')} {val}".strip(), [])
    title = f"{OUTLINE_KINDS[kind]} {val}"
    if kind == "issue":
        return report.topic_outline(title + " 期", issue=snap.issue_by_date.get(val) or {})
    low = val.lower()
    get = {"brand": lambda r: r.spec.brand, "tech": lambda r: r.spec.panel_tech, "maker": lambda r: r.maker}[kind]
    recs = [r for r in snap.records.values() if r.confidence != Confidence.E and (get(r) or "").lower() == low]
    return report.topic_outline(title, recs)


def timeline_ctx(snap: "Snapshot", q: dict) -> dict:
    """/timeline 頁的內容。?draft=1 才組週摘要草稿（?d= 指定期，預設最新一期）；?topic= 組簡報大綱。都只放進 textarea，不寄信。"""
    dates = [i["date"] for i in snap.issues]
    d = q.get("d", "") if q.get("d", "") in dates else (dates[0] if dates else "")
    draft = None
    if q.get("draft") == "1":
        top = [t["title"] for t in issue_top3(snap, d)] if d else []
        draft = report.weekly_summary_draft(snap.issue_by_date.get(d), d, top)
    topic = (q.get("topic") or "")[:120]
    return {"tl": launch_timeline(snap), "fab": fab_schedule(snap), "fab_mass": FAB_MASS, "dates": dates, "d": d,
            "draft": draft, "topics": outline_topics(snap), "topic": topic,
            "outline": topic_outline_text(snap, topic) if topic else None}


def _xml(s) -> str:
    """XML 文字跳脫；拿掉 XML 1.0 不允許的控制字元。"""
    s = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", str(s or ""))
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


FEED_MAX = 20


def issues_feed(snap: "Snapshot") -> str:
    """30：歷期週報的 Atom 訂閱（/feed.xml，要登入）。連結用相對路徑（依訂閱網址解析，不讀 Host 標頭）。
    每期一則：標題＝日期，內容＝各類數字＋本期 3 個重點。"""
    issues = snap.issues[:FEED_MAX]
    updated = (issues[0]["date"] if issues else datetime.now(TZ).strftime("%Y-%m-%d")) + "T22:00:00+08:00"
    out = ['<?xml version="1.0" encoding="utf-8"?>', '<feed xmlns="http://www.w3.org/2005/Atom">',
           "<title>面板雷達週報</title>", '<link rel="alternate" href="/issues"/>', '<link rel="self" href="/feed.xml"/>',
           "<id>tag:panel-radar,2026:issues</id>", f"<updated>{updated}</updated>",
           "<author><name>面板雷達</name></author>"]
    for i in issues:
        d, c = i["date"], i["counts"]
        nums = (f"新機 {c.get('new', 0)}、規格更新 {c.get('updated', 0)}、傳聞證實 {c.get('rumor_confirmed', 0)}、"
                f"平台 {c.get('platform', 0)}、面板廠 {c.get('fab', 0)}")
        try:
            tops = [t["title"] for t in issue_top3(snap, d)]
        except Exception:
            tops = []
        body = nums + ("。重點：" + "；".join(tops) if tops else "。")
        out += ["<entry>", f"<title>{_xml('週報 ' + d)}</title>", f'<link rel="alternate" href="/issue/{_xml(d)}"/>',
                f"<id>tag:panel-radar,2026:issue-{_xml(i.get('mail_date') or d)}</id>",  # DI-082：id 不跟著改日期變
                f"<updated>{_xml(d)}T22:00:00+08:00</updated>",  # DI-104（12-29）：上一行的註解曾把這個欄位吃掉
                f"<summary>{_xml(body)}</summary>", "</entry>"]
    out.append("</feed>")
    return "\n".join(out) + "\n"


HEALTH_WARN_DAYS, HEALTH_BAD_DAYS = 3, 7  # 蒐集一週跑 5 次，最長間隔 2 天


def site_checks(db: DB, cfg: dict, now: datetime, records: list[PanelRecord]) -> dict:
    """DI-108（12-29）：網頁版也跑週報信、Excel 用的同一套系統健康與資料查核（health.build，本期＝最近 7 天）。
    每一項加 anchor，首頁的標題連到狀態頁那一項。失敗不影響網頁。"""
    from . import health
    try:
        h = health.build(db, cfg, now, records, 7)
    except Exception as exc:
        log.warning("資料查核失敗：%s", exc)
        return {}
    for i, c in enumerate((h.get("ops") or []) + (h.get("quality") or [])):
        c["anchor"] = f"check-{i + 1}"
    return h


def health_line(last_run: dict, sync: dict, now: datetime | None = None, checks: dict | None = None) -> dict:
    """I85：首頁一句白話的系統健康（level ok／warn／bad、text、tips）。
    只看已經有的資料：最近一次蒐集多久以前、來源有幾個出錯、AI 檢查、NAS 同步有沒有失敗。不另外連網。
    DI-108：給了 checks（health.build）就併進去：等級取最嚴重的、items 列出每一項要注意的標題（連到狀態頁），
    和信、Excel 同一個結論；來源抓不到改用 checks 的「新聞來源」那項（數字才和信一樣）。"""
    now = now or now_utc()
    tips: list[str] = []
    level = "ok"
    iso = (last_run or {}).get("iso") or ""
    try:
        fin = datetime.fromisoformat(iso)
        if fin.tzinfo is None:
            fin = fin.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        fin = None
    if fin is None:
        return {"level": "warn", "text": "還看不到蒐集紀錄，第一次蒐集完成後這裡會顯示系統狀態。", "tips": [], "items": []}
    days = max(0.0, (now - fin).total_seconds() / 86400)
    ago = "不到 1 天前" if days < 1 else f"{int(days)} 天前"
    if days > HEALTH_BAD_DAYS:
        level = "bad"
        tips.append(f"已經 {int(days)} 天沒有蒐集，到 GitHub 的 Actions 看 collect 有沒有跑")
    elif days > HEALTH_WARN_DAYS:
        level = "warn"
        tips.append(f"{int(days)} 天沒有蒐集（平常最多隔 2 天）")
    st = (last_run or {}).get("stats") or {}
    srcs = st.get("sources") if isinstance(st.get("sources"), dict) else {}
    errs = st.get("source_errors") if isinstance(st.get("source_errors"), dict) else {}
    if srcs:
        bad = sum(1 for n in srcs if n in errs)
        if bad * 2 > len(srcs):
            level = "bad" if level == "bad" else "warn"
            tips.append(f"{len(srcs)} 個來源有 {bad} 個抓不到")
        elif bad:
            tips.append(f"{bad} 個來源抓不到（其他 {len(srcs) - bad} 個正常）")
    probe = st.get("llm_probe") if isinstance(st.get("llm_probe"), dict) else {}
    if probe and not any(v == "ok" for v in probe.values()):
        level = "bad" if level == "bad" else "warn"
        tips.append("AI 檢查沒通過，這次可能沒有萃取新規格")
    if (sync or {}).get("error"):
        level = "bad" if level == "bad" else "warn"
        tips.append("NAS 最近一次同步失敗，網頁可能不是最新資料（看「狀態與更新」）")
    items: list[dict] = []
    if checks:
        rank = {"ok": 0, "warn": 1, "bad": 2}
        items = [{"name": c["name"], "level": c["level"], "label": c.get("label", ""), "detail": c.get("detail", ""),
                  "anchor": c.get("anchor", "")}
                 for c in (checks.get("ops") or []) + (checks.get("quality") or []) if c.get("level") != "ok"]
        tips = [t for t in tips if "個來源" not in t]  # 來源那句以 checks 為準，數字和信一樣
        worst = checks.get("level") or "ok"
        if rank.get(worst, 0) > rank[level]:
            level = worst
    head = {"ok": "系統正常", "warn": "要留意", "bad": "有問題"}[level]
    if items:
        head += f"（{len(items)} 項，和週報信同一份檢查）"
    text = f"{head}：最近一次蒐集是 {ago}（{tw(fin, '%m-%d %H:%M')}）"
    return {"level": level, "text": text + ("。" if not tips else "，" + "；".join(tips) + "。"), "tips": tips, "items": items}


PEER_PCT, PEER_MAX = 15, 8


def price_peers(snap: "Snapshot", key: str, pct: int = PEER_PCT, limit: int = PEER_MAX) -> list[dict]:
    """161：同價位競品。美元起價在這款 ±pct% 內、不是 E 也不是 D 傳聞、不是同品牌同機型的其他選配；
    同一個品牌＋機型只列一次（價差最小的那筆）。價差小的在前，同價差時尺寸接近的在前。沒有價格回傳空清單。"""
    rec = snap.records.get(key)
    base = _price_usd(rec) if rec else None
    if not base:
        return []
    me = ((rec.spec.brand or "").lower(), (rec.spec.model or "").lower())
    msz = rec.spec.size_inch or rec.size_inferred or 0
    best: dict[tuple, tuple] = {}
    for r in snap.records.values():
        if r.key == key or r.confidence in (Confidence.D, Confidence.E):
            continue
        bm = ((r.spec.brand or "").lower(), (r.spec.model or "").lower())
        if bm == me:
            continue
        p = _price_usd(r)
        if not p or abs(p - base) > base * pct / 100:
            continue
        sz = r.spec.size_inch or r.size_inferred or 0
        score = (abs(p - base), abs(sz - msz) if sz and msz else 99, r.key)
        if bm not in best or score < best[bm][0]:
            best[bm] = (score, r, p)
    out = []
    for score, r, p in sorted(best.values(), key=lambda x: x[0])[:limit]:
        row = model_row(r)
        diff = p - base
        row["diff"] = "同價" if diff == 0 else (f"貴 US${diff:,}" if diff > 0 else f"便宜 US${-diff:,}")
        out.append(row)
    return out


# 172：相似機型。每項差多少算「差一級」：尺寸 1 吋、水平解析度 640、刷新率 60Hz、SDR 200 nits、DCI-P3 15%
SIMILAR_SCALE = {"sz": 1.0, "rw": 640, "hz": 60, "sdr": 200, "p3": 15}
SIMILAR_MISSING = 0.6   # 一邊沒有這項資料：算差 0.6 級（不知道不等於一樣）
SIMILAR_TECH = 1.5      # OLED 與非 OLED 不同：算差 1.5 級
SIMILAR_MAX_DIST = 3.0  # 總差超過 3 級就不算相似
SIMILAR_MAX = 6
# DI-UI-06：長寬比（寬÷高）差超過 0.06 算不同（16:10＝1.6、16:9≈1.78、3:2＝1.5 彼此都不同），算差 1.5 級。
# 只用文章寫明的解析度寬高；任一邊缺寬或高就不比長寬比（不從尺寸或推算解析度估算，也不另外扣分）。
SIMILAR_ASPECT = 1.5
SIMILAR_ASPECT_TOL = 0.06


def _aspect(row: dict) -> float | None:
    w, h = row.get("rw") or 0, row.get("rh") or 0
    return w / h if w > 0 and h > 0 else None


def similar_models(snap: "Snapshot", key: str, limit: int = SIMILAR_MAX) -> list[dict]:
    """172：依規格距離找相似機型（尺寸、解析度、長寬比、刷新率、SDR 亮度、DCI-P3、是否 OLED）。不含 D／E、不含同品牌同機型；
    同一個品牌＋機型只列最像的那筆；這款連尺寸都不知道就不推薦。每筆附「為什麼像」（差距最小的兩三項）。"""
    rec = snap.records.get(key)
    if not rec:
        return []
    me = model_row(rec)
    if not me["sz"]:
        return []
    mine = ((rec.spec.brand or "").lower(), (rec.spec.model or "").lower())
    my_oled = _is_oled(me["t"])
    my_ar = _aspect(me)
    best: dict[tuple, tuple] = {}
    rows = getattr(snap, "rows", None)  # 快照已經算好的每款一列（不含 E），不用每次重算
    if rows is None:
        rows = [model_row(r) for r in snap.records.values()]
    for o in rows:
        if o["k"] == key or o["c"] in ("D", "E") or not o["sz"]:
            continue
        bm = (o["b"].lower(), o["m"].lower())
        if bm == mine:
            continue
        dist, close = 0.0, []
        for f, scale in SIMILAR_SCALE.items():
            a, b = me.get(f) or None, o.get(f) or None
            if a is None or b is None:
                dist += SIMILAR_MISSING if (a is not None or b is not None) else 0
                continue
            d = abs(a - b) / scale
            dist += d
            if d < 0.35:
                close.append((d, f))
        if me["t"] and o["t"]:
            if _is_oled(o["t"]) != my_oled:
                dist += SIMILAR_TECH
            else:
                close.append((0.0, "t"))
        elif me["t"] or o["t"]:
            dist += SIMILAR_MISSING
        o_ar = _aspect(o)
        if my_ar is not None and o_ar is not None:
            if abs(my_ar - o_ar) > SIMILAR_ASPECT_TOL:
                dist += SIMILAR_ASPECT
            else:
                close.append((0.0, "ar"))
        if dist > SIMILAR_MAX_DIST:
            continue
        score = (round(dist, 4), o["k"])
        if bm not in best or score < best[bm][0]:
            best[bm] = (score, o, close)
    label = {"sz": "尺寸", "rw": "解析度", "ar": "長寬比", "hz": "刷新率", "sdr": "亮度", "p3": "色域", "t": "OLED" if my_oled else "非 OLED"}
    out = []
    for score, o, close in sorted(best.values(), key=lambda x: x[0])[:limit]:
        o = dict(o)  # 快照的列是共用的，不要改到它
        order = ["sz", "t", "rw", "ar", "hz", "sdr", "p3"]  # 一樣近時，先講尺寸、技術
        why = [label[f] for _, f in sorted(close, key=lambda x: (x[0], order.index(x[1])))[:3]]
        o["why"] = ("相近：" + "、".join(why)) if why else "整體最接近"
        o["dist"] = score[0]
        out.append(o)
    return out


# 147：機型生命週期（只用第一次看到與最後更新推算，不是官方停產資訊）
LIFE_NEW_DAYS, LIFE_STALE_DAYS = 90, 180


def lifecycle(rec: PanelRecord, now: datetime | None = None) -> dict:
    """147：傳聞（D）→ 新上市（第一次看到 ≤ 90 天）→ 追蹤中 → 可能已停更（最後更新超過 180 天）。"""
    now = now or now_utc()

    def days(dt):
        if not dt:
            return None
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return max(0, (now - dt).days)

    tracked, quiet = days(rec.first_seen), days(rec.last_updated)
    if rec.confidence == Confidence.D:
        stage = "傳聞階段"
    elif quiet is not None and quiet > LIFE_STALE_DAYS:
        stage = "可能已停更"
    elif tracked is not None and tracked <= LIFE_NEW_DAYS:
        stage = "新上市"
    else:
        stage = "追蹤中"
    parts = [stage]
    if tracked is not None:
        parts.append(f"已追蹤 {tracked} 天")
    if quiet is not None:
        parts.append("今天有更新" if quiet == 0 else f"{quiet} 天沒有新消息")
    return {"stage": stage, "tracked": tracked, "quiet": quiet, "text": "・".join(parts)}


# I62：機型頁「這頁用到的名詞」，點一下看解釋。名稱對 GLOSSARY 的第一欄；條件是這款規格文字裡出現的字，
# 或這款有該欄位的值（欄位名稱開頭加 @）
TERM_HINTS = [
    ("OLED", ["oled"]), ("Tandem OLED（雙層 OLED）", ["tandem", "雙層"]), ("Mini LED", ["mini led", "mini-led", "miniled"]),
    ("LCD 與 IPS", ["ips", "lcd"]), ("LTPO", ["ltpo"]), ("IGZO（氧化物背板）", ["igzo", "oxide", "氧化物"]),
    ("刷新率（Hz）", ["@refresh_hz"]), ("VRR（可變刷新率）", ["@vrr_tech", "@vrr_range", "vrr", "g-sync", "freesync"]),
    ("亮度（nits）", ["@sdr_nits", "@hdr_peak_nits"]), ("色域（sRGB、DCI-P3、Adobe RGB）", ["@srgb_pct", "@dci_p3_pct", "@adobe_rgb_pct"]),
    ("色準 ΔE", ["@delta_e"]), ("對比", ["@contrast"]), ("PWM 調光", ["@pwm_hz", "pwm"]), ("PPI（像素密度）", ["@ppi"]),
    ("面板料號", ["@panel_model"]), ("可信度 A～E", ["@always"]),
]


def _has_word(text: str, h: str) -> bool:
    """短的英文縮寫（ips、lcd、pwm、vrr）要整個字，不然 chips 會算成 IPS；oled 照樣比對（AMOLED 也是 OLED）。"""
    if len(h) <= 4 and h != "oled" and h.isascii():
        return re.search(r"(?<![a-z])" + re.escape(h) + r"(?![a-z])", text) is not None
    return h in text


def model_terms(rec: PanelRecord) -> list[tuple[str, str]]:
    """I62：只列這款機型頁真的會看到的名詞（依 TERM_HINTS），順序照怎麼用頁。"""
    s = rec.spec.model_dump()
    text = " ".join(str(x) for k, v in s.items() if k != "evidence" and v not in (None, "", [])
                    for x in (v if isinstance(v, list) else [v])).lower()
    have = {k for k, v in s.items() if v not in (None, "", [])} | {"always"}
    if rec.ppi:
        have.add("ppi")
    defs = dict(GLOSSARY)
    out = []
    for term, hints in TERM_HINTS:
        if term in defs and any((h[1:] in have) if h.startswith("@") else _has_word(text, h) for h in hints):
            out.append((term, defs[term]))
    return out


def palette_items(snap: "Snapshot") -> dict:
    """Ctrl+K 指令面板的清單：機型（key、名稱、短規格、解析度叫法）與歷期週報日期。頁面清單寫在 app.js。
    DI-UI-04：第 4 欄是解析度同義字（WQXGA、FHD…），rw 是要整個詞才算中的叫法（和查找頁同一份）。"""
    models = []
    for r in snap.rows:
        short = " ".join(x for x in [f'{r["sz"]:g}"' if r["sz"] else "", r["t"], r["r"], f'{r["hz"]:g}Hz' if r["hz"] else ""] if x)
        m = re.match(r"\s*(\d{3,4})\D+(\d{3,4})", r.get("r") or "")
        models.append([r["k"], f'{r["b"]} {r["m"]}'.strip(), short, " ".join(res_aliases(*m.groups())) if m else ""])
    models.sort(key=lambda m: m[1].lower())
    # I31：Ctrl+K 輸入時也提示資料裡既有的品牌與面板料號（去重、不分大小寫；料號欄有 / , ; 分隔多個時拆開）
    brands: dict[str, str] = {}
    pms: dict[str, str] = {}
    for r in snap.rows:
        b = (r.get("b") or "").strip()
        if b:
            brands.setdefault(b.lower(), b)
        for p in re.split(r"[/,;，、|]+", r.get("pm") or ""):
            p = p.strip()
            if p:
                pms.setdefault(re.sub(r"[-_\s.]+", "", p.lower()), p)
    return {"models": models, "issues": [i["date"] for i in snap.issues], "rw": RES_WORDS,
            "brands": sorted(brands.values(), key=str.lower), "pms": sorted(pms.values(), key=str.lower)}


# ---------------------------------------------------------------- 還沒看過的


def watch_snapshot(rec: PanelRecord) -> dict:
    """關注用的快照：每個有值欄位的顯示值，加上可信度。"""
    out = {f["label"]: str(f["v"]) for f in field_rows(rec)}
    out["可信度"] = rec.confidence.label
    return out


WATCH_GROUPS = ["客戶專案", "競品", "新技術"]  # I16 預設分組；也可以自己取名
WATCH_GROUP_NONE = "_none"
WATCH_TYPES = {"model": "機型", "pm": "料號", "brand": "品牌", "tech": "技術"}  # I17
TARGET_FIELD = {"pm": "pm", "brand": "b", "tech": "t"}  # 類型 → model_row 欄位
THR_FIELDS = {"sdr": "sdr_nits", "hz": "refresh_hz", "p3": "dci_p3_pct"}  # I19 可設門檻的數值欄位


def _fold(v) -> str:
    return str(v or "").strip().casefold()


def target_key(typ: str, val: str) -> str:
    return f"{typ}:{(val or '').strip()}"


def target_rows(snap: "Snapshot", typ: str, val: str) -> list[dict]:
    """料號／品牌／技術底下現在的機型（不含 E）。比對不分大小寫。"""
    f, want = TARGET_FIELD.get(typ), _fold(val)
    return [r for r in snap.rows if f and want and _fold(r.get(f)) == want] if f else []


def target_snapshot(snap: "Snapshot", typ: str, val: str) -> dict:
    """非機型關注的快照：{機型 key: 那款機型 watch_snapshot 的 JSON}。格式仍是 {名稱: 字串}，可直接放進 watch.json。"""
    return {r["k"]: json.dumps(watch_snapshot(snap.records[r["k"]]), ensure_ascii=False, sort_keys=True)
            for r in target_rows(snap, typ, val) if r["k"] in snap.records}


def _first_num(v):
    m = re.search(r"-?\d+(?:\.\d+)?", str(v or "").replace(",", ""))
    return float(m.group()) if m else None


def thr_labels(thr) -> dict:
    """{"sdr": 50} → {"SDR 亮度": 50.0}（watch_snapshot 用的是欄位中文名）。"""
    out = {}
    for f, v in (thr or {}).items():
        if f in THR_FIELDS:
            try:
                out[report.FIELD_LABELS.get(THR_FIELDS[f], THR_FIELDS[f])] = float(v)
            except (TypeError, ValueError):
                continue
    return out


def over_thr(label: str, old, new, thr: dict) -> bool:
    """I19：設了門檻的欄位，兩邊都有數字且差距沒超過門檻 → 不算變動。沒設門檻＝任何不同都算。"""
    if label not in thr:
        return True
    a, b = _first_num(old), _first_num(new)
    if a is None or b is None:
        return True
    return abs(b - a) > thr[label]


def _diff(old: dict, new: dict, thr: dict, prefix: str = "") -> list[dict]:
    return [{"label": prefix + f, "old": old.get(f, ""), "new": new.get(f, "")}
            for f in list(new) + [f for f in old if f not in new]
            if old.get(f, "") != new.get(f, "") and over_thr(f, old.get(f, ""), new.get(f, ""), thr)]


def _target_changes(snap: "Snapshot", old: dict, new: dict, thr: dict) -> list[dict]:
    """非機型關注的變動＝底下機型的新增、離開或規格變動。"""
    out = []
    for mk in list(new) + [m for m in old if m not in new]:
        o, n = old.get(mk), new.get(mk)
        if o == n:
            continue
        rec = snap.records.get(mk)
        name = f"{rec.spec.brand or ''} {rec.spec.model or ''}".strip() if rec else (mk.split("|")[1] if "|" in mk else mk)
        if o is None:
            out.append({"label": "新增機型", "old": "", "new": name})
        elif n is None:
            out.append({"label": "不再列入", "old": name, "new": ""})
        else:
            try:
                od, nd = json.loads(o), json.loads(n)
            except (TypeError, ValueError):
                od, nd = {}, {}
            out += _diff(od if isinstance(od, dict) else {}, nd if isinstance(nd, dict) else {}, thr, name + " ")
    return out


def _target_link(typ: str, val: str) -> str:
    if typ == "pm":
        return "/panel?p=" + quote(val, safe="")
    return "/search?" + ("fb=" if typ == "brand" else "ft=") + quote(val, safe="")


# ---------------------------------------------------------------- Wave 7A 筆記、收藏與報告狀態
# 36 機型筆記與標籤、I63 筆記貼在機型／料號／技術、37 文章與訊號收藏、I66「已寫進報告」、142 只給自己的備註。
# 全部存在 NAS 的 web-state/notes.json（不進 git、不送 GitHub、不對外分享）。
# 對答案掛勾：收藏＝「猜這筆以後會用到」，標「已寫進報告」＝對答案；notes_view 的 stats.rate 是收藏後真的寫進報告的比例，只顯示不改任何排序或權重。
NOTE_TYPES = {"model": "機型", "pm": "料號", "tech": "技術", "art": "文章", "sig": "訊號", "page": "頁面"}
NOTE_TEXT_MAX, NOTE_TAG_LEN, NOTE_TAGS_MAX, NOTE_CMT_LEN, NOTE_CMTS_MAX, NOTES_MAX = 2000, 20, 12, 500, 50, 3000
NOTE_CMP_LEN = 200  # DI-113：比較表「我的備註」併進機型筆記（cmp 欄），和原本一樣最多 200 字


# DI-113（12-29）：這些自訂以前只存在瀏覽器（換手機、清瀏覽器資料就沒了），改成也存在 NAS 的 prefs.json。
# 瀏覽器那份當快取；每一項可以勾「只用在這台裝置」（存在瀏覽器 di-local-only，不送 NAS）。
# 不同步的：di-recent（最近查過）、di-cmp（正在比較哪幾款）、di-scroll、di-toast 這類暫時的狀態；di-dash-log 是儀表板的操作紀錄。
PREF_KEYS = {"di-nav": "自訂選單", "di-ui": "字級與密度", "di-saved": "查找存的條件", "di-sig-saved": "訊號存的條件",
             "di-cols": "查找表顯示哪些欄", "di-colw": "查找表欄寬", "di-src-weights": "來源權重", "di-dash": "我的儀表板"}
PREF_MAX_LEN, PREF_TOTAL_MAX = 20000, 120000


def clean_prefs(raw) -> dict:
    out, total = {}, 0
    for k, e in (raw.items() if isinstance(raw, dict) else []):
        if k not in PREF_KEYS or not isinstance(e, dict):
            continue
        v = e.get("v")
        if v is not None and (not isinstance(v, str) or len(v) > PREF_MAX_LEN):
            continue
        total += len(v or "")
        if total > PREF_TOTAL_MAX:
            break
        out[k] = {"v": v, "at": str(e.get("at") or "")[:40]}
    return out


def note_key(typ: str, val: str) -> str:
    return f"{typ}:{_fold(val) if typ in ('pm', 'tech') else str(val or '').strip()}"


def clean_tags(v) -> list[str]:
    """「客戶A, OLED、#待查」→ ["客戶A", "OLED", "待查"]；去重（不分大小寫）、每個最多 20 字、最多 12 個。"""
    parts = v if isinstance(v, list) else re.split(r"[,，、;；#\s]+", str(v or ""))
    out, seen = [], set()
    for p in parts:
        t = str(p or "").strip().lstrip("#")[:NOTE_TAG_LEN]
        if t and t.casefold() not in seen:
            seen.add(t.casefold())
            out.append(t)
    return out[:NOTE_TAGS_MAX]


def note_target(typ: str, val: str, label: str = "") -> dict | None:
    """檢查要貼筆記或收藏的對象。文章只收 http/https；訊號、頁面只收站內路徑或 http/https。不合格回 None。"""
    typ, val = str(typ or ""), str(val or "").strip()[:600]
    if typ not in NOTE_TYPES or not val:
        return None
    if typ == "model":
        link = "/model?k=" + quote(val, safe="")
    elif typ in ("pm", "tech"):
        link = _target_link(typ, val)
    elif typ == "art":
        link = archive.safe_url(val)
    else:
        link = archive.safe_url(val) or (val if _safe_back(val, "") == val else "")
    if not link:
        return None
    lab = re.sub(r"\s+", " ", str(label or "")).strip()[:160] or val[:160]
    return {"type": typ, "val": val, "label": lab, "link": link}


def _note_empty(e: dict) -> bool:
    return not (e.get("note") or e.get("tags") or e.get("cmts") or e.get("bm") or e.get("report") or e.get("cmp"))


def clean_note_entry(e) -> dict | None:
    if not isinstance(e, dict):
        return None
    t = note_target(e.get("type"), e.get("val"), e.get("label"))
    if not t:
        return None
    cm = [{"at": str(c.get("at", ""))[:40], "text": str(c.get("text", ""))[:NOTE_CMT_LEN]}
          for c in (e.get("cmts") or []) if isinstance(c, dict) and str(c.get("text", "")).strip()][-NOTE_CMTS_MAX:]
    out = t | {"note": str(e.get("note") or "")[:NOTE_TEXT_MAX], "tags": clean_tags(e.get("tags") or []), "cmts": cm,
               "bm": bool(e.get("bm")), "report": bool(e.get("report")), "at": str(e.get("at") or "")[:40],
               "bm_at": str(e.get("bm_at") or "")[:40], "report_at": str(e.get("report_at") or "")[:40],
               "cmp": str(e.get("cmp") or "")[:NOTE_CMP_LEN]}
    return None if _note_empty(out) else out


def note_apply(e: dict, op: str, data: dict, at: str) -> dict:
    """op：save（筆記＋標籤）、comment（加一則備註）、cdel（刪第 i 則備註）、flag（bm 收藏／report 已寫進報告）。回傳新的紀錄。"""
    e = dict(e)
    if op == "save":
        e["note"] = str(data.get("note") or "")[:NOTE_TEXT_MAX]
        e["tags"] = clean_tags(data.get("tags"))
    elif op == "comment":
        txt = str(data.get("text") or "").strip()[:NOTE_CMT_LEN]
        if not txt:
            raise ValueError("備註是空的")
        e["cmts"] = (list(e.get("cmts") or []) + [{"at": at, "text": txt}])[-NOTE_CMTS_MAX:]
    elif op == "cdel":
        cm = list(e.get("cmts") or [])
        try:
            i = int(data.get("i"))
        except (TypeError, ValueError):
            raise ValueError("找不到這則備註")
        if not 0 <= i < len(cm):
            raise ValueError("找不到這則備註")
        cm.pop(i)
        e["cmts"] = cm
    elif op == "cmp":  # DI-113：比較表的備註（以前只存在瀏覽器），空白＝清掉
        e["cmp"] = str(data.get("text") or "")[:NOTE_CMP_LEN]
    elif op == "flag":
        f = data.get("flag")
        if f not in ("bm", "report"):
            raise ValueError("不認得的標記")
        on = bool(data.get("on"))
        e[f] = on
        e[f + "_at"] = at if on else ""
    else:
        raise ValueError("不認得的動作")
    e["at"] = at
    return e


def notes_view(notes: dict, typ: str = "", tag: str = "", flag: str = "") -> dict:
    """清單頁／抽屜用：依最後更新排序，可依類型、標籤、收藏／已寫進報告／還沒寫篩選。"""
    rows = sorted((e for e in notes.values() if isinstance(e, dict)), key=lambda e: e.get("at", ""), reverse=True)
    tags: dict[str, int] = {}
    for e in rows:
        for t in e.get("tags", []):
            tags[t] = tags.get(t, 0) + 1
    bm = [e for e in rows if e.get("bm")]
    stats = {"n": len(rows), "bm": len(bm), "report": sum(1 for e in rows if e.get("report")),
             "bm_report": sum(1 for e in bm if e.get("report"))}
    stats["rate"] = round(stats["bm_report"] / stats["bm"] * 100) if stats["bm"] else None
    if typ in NOTE_TYPES:
        rows = [e for e in rows if e.get("type") == typ]
    if tag:
        rows = [e for e in rows if tag.casefold() in (t.casefold() for t in e.get("tags", []))]
    if flag == "bm":
        rows = [e for e in rows if e.get("bm")]
    elif flag == "report":
        rows = [e for e in rows if e.get("report")]
    elif flag == "todo":
        rows = [e for e in rows if e.get("bm") and not e.get("report")]
    return {"items": [e | {"type_label": NOTE_TYPES[e["type"]], "at_tw": tw(e.get("at") or None)} for e in rows[:500]],
            "tags": sorted(tags.items(), key=lambda kv: (-kv[1], kv[0].casefold())), "stats": stats, "types": NOTE_TYPES}


def model_note_targets(notes: dict, rec: PanelRecord, mrow: dict) -> list[dict]:
    """機型頁的筆記區：這款機型、它的面板料號、面板技術各一格（沒有料號或技術就不列）。"""
    out = []
    for typ, val, label in (("model", rec.key, f"{rec.spec.brand or ''} {rec.spec.model or ''}".strip()),
                            ("pm", mrow.get("pm") or "", mrow.get("pm") or ""), ("tech", mrow.get("t") or "", mrow.get("t") or "")):
        t = note_target(typ, val, label)
        if t:
            e = notes.get(note_key(typ, val)) or {}
            out.append(t | {"type_label": NOTE_TYPES[typ], "note": e.get("note", ""), "tags": e.get("tags", []),
                            "cmts": e.get("cmts", []), "bm": e.get("bm", False), "report": e.get("report", False),
                            "cmp": e.get("cmp", "")})
    return out


def watch_items(snap: "Snapshot", watches: dict, prefs: dict | None = None) -> list[dict]:
    """關注清單與從上次看過以來的變動。紀錄被合併或改名時用 resolve_key 找現在那一筆。
    prefs（State.watch_prefs）：types 決定類型（沒寫＝機型）、groups 分組、thr 各自的門檻。"""
    prefs = prefs or {}
    types, groups, thrs = prefs.get("types") or {}, prefs.get("groups") or {}, prefs.get("thr") or {}
    out = []
    for k, w in watches.items():
        typ = types.get(k) if types.get(k) in TARGET_FIELD else "model"
        thr = thr_labels(thrs.get(k))
        base = {"k": k, "type": typ, "type_label": WATCH_TYPES[typ], "group": str(groups.get(k) or ""),
                "thr": dict(thrs.get(k) or {})}
        if typ != "model":
            val = k.split(":", 1)[1] if ":" in k else k
            old, new = w.get("snap") or {}, target_snapshot(snap, typ, val)
            out.append(base | {"cur": "", "val": val, "name": f"{WATCH_TYPES[typ]} {val}", "link": _target_link(typ, val),
                               "changes": _target_changes(snap, old, new, thr), "missing": False, "row": None,
                               "snap": new, "n": len(new)})
            continue
        rec = snap.records.get(k)
        if not rec:
            alt = resolve_key(snap, k)
            rec = snap.records.get(alt[0]) if len(alt) == 1 else None
        if not rec:
            out.append(base | {"name": k.split("|")[1] if "|" in k else k, "changes": [], "missing": True, "row": None})
            continue
        old, new = w.get("snap") or {}, watch_snapshot(rec)
        out.append(base | {"cur": rec.key, "name": f"{rec.spec.brand or ''} {rec.spec.model or ''}".strip(),
                           "link": "/model?k=" + quote(rec.key, safe=""),
                           "changes": _diff(old, new, thr), "missing": False, "row": model_row(rec), "snap": new})
    out.sort(key=lambda x: (not x["changes"], x["name"].lower()))
    return out


def watch_groups(items: list[dict], prefs: dict | None = None) -> list[dict]:
    """首頁的分組篩選：預設三組＋自己取名的＋未分組，附款數。"""
    used = [g for g in dict.fromkeys(str(v) for v in ((prefs or {}).get("groups") or {}).values()) if g and g not in WATCH_GROUPS]
    names = WATCH_GROUPS + sorted(used)
    out = [{"name": g, "label": g, "n": sum(1 for w in items if w["group"] == g)} for g in names]
    out.append({"name": WATCH_GROUP_NONE, "label": "未分組", "n": sum(1 for w in items if not w["group"])})
    return out


def filter_watch_group(items: list[dict], wg: str) -> list[dict]:
    if not wg:
        return items
    if wg == WATCH_GROUP_NONE:
        return [w for w in items if not w["group"]]
    return [w for w in items if w["group"] == wg]


def _muted_set(muted) -> set[str]:
    return {_fold(b) for b in (muted or []) if _fold(b)}


def signal_brand(g: dict) -> str:
    """訊號屬於哪個品牌：市場訊號有 brand 欄；趨勢訊號看 key（bm:品牌:面板廠、qt:品牌:值:季）。"""
    if g.get("brand"):
        return str(g["brand"])
    key = str(g.get("key") or "")
    if key.startswith("bm:"):
        return key.split(":")[1] if key.count(":") >= 2 else ""
    if key.startswith("qt:品牌:"):
        return key.split(":")[2] if key.count(":") >= 3 else ""
    return ""


def signal_muted(g: dict, ms: set[str]) -> bool:
    """I20：品牌欄相同，或標題裡整個詞出現靜音的品牌名。"""
    if not ms:
        return False
    if _fold(signal_brand(g)) in ms:
        return True
    title = str(g.get("title") or "")
    return any(re.search(r"(?<![0-9A-Za-z])" + re.escape(b) + r"(?![0-9A-Za-z])", title, re.I) for b in ms)


def mute_signals(items: list[dict], muted) -> list[dict]:
    """只過濾要顯示的清單（回傳新 list），原始資料不動。"""
    ms = _muted_set(muted)
    return [g for g in items if not signal_muted(g, ms)] if ms else list(items)


def new_model_rows(snap: "Snapshot", days: int = 7) -> list[dict]:
    """I18：近 days 天第一次看到的新機（給 app.js 和存下的條件比對）。"""
    since = (datetime.now(TZ) - timedelta(days=days)).strftime("%Y-%m-%d")
    return [r for r in snap.rows if (r.get("fs") or "") >= since]


def unseen_for(state: "State", snap: "Snapshot") -> dict:
    """unseen() 帶上分組／類型／門檻與靜音品牌。"""
    return unseen(snap, state.seen(), state.watches(), state.watch_prefs(), state.muted_brands())


def unseen(snap: Snapshot, seen: dict, watches: dict | None = None, prefs: dict | None = None, muted=None) -> dict:
    items = seen.get("items", {})
    baseline = seen.get("baseline", "")
    recs_new, recs_upd = [], []
    for row in snap.rows:
        lu = snap.base_updated.get(row["k"], "")
        if not lu or lu <= baseline:
            continue
        s = items.get("rec:" + row["k"])
        if s and s.get("at", "") >= lu:
            continue
        rec = snap.records[row["k"]]
        (recs_new if rec.first_seen.isoformat() > (s or {}).get("at", baseline) else recs_upd).append(row)
    sigs = []
    for g in mute_signals(snap.signals, muted):
        s = items.get("sig:" + g["key"])
        if s is None:
            sigs.append(g)
        elif g.get("thr") and isinstance(g.get("v"), (int, float)) and isinstance(s.get("v"), (int, float)) \
                and abs(g["v"] - s["v"]) >= g["thr"]:
            sigs.append(g | {"again": True})
    issues = [i for i in snap.issues if ("issue:" + i["date"]) not in items and i["date"] >= baseline[:10]
              and not (i.get("mail_date") and ("issue:" + i["mail_date"]) in items)]  # DI-082：舊日期標過已看也算
    key = lambda r: (r["lu"], r["b"].lower(), r["m"].lower())
    watched = [w for w in watch_items(snap, watches or {}, prefs) if w["changes"]]
    return {"new": sorted(recs_new, key=key, reverse=True), "updated": sorted(recs_upd, key=key, reverse=True),
            "signals": sigs, "issues": issues, "watch": watched,
            "count": len(recs_new) + len(recs_upd) + len(sigs) + len(issues) + len(watched)}


# ---------------------------------------------------------------- 更正


def correction_csv(rec: PanelRecord, values: dict, exclude: bool, note: str) -> tuple[str, list[str]]:
    """機型頁填的更正 → 一列 CSV（和 corrections 資料夾同格式）。回傳（CSV 文字, 錯誤）。"""
    errors = []
    clean = {}
    for _, f in EDIT_FIELDS:
        v = str(values.get(f, "") or "").strip()
        if not v:
            continue
        if v.startswith(_BAD_LEAD) or "\n" in v or len(v) > 200:
            errors.append(f"{f}：不能以 = + @ 開頭、不能換行、最多 200 字")
            continue
        clean[f] = v
    note = (note or "").strip()
    if not note or note.startswith(_BAD_LEAD) or "\n" in note or len(note) > 200:
        errors.append("來源說明必填，一行、200 字以內")
    if not clean and not exclude:
        errors.append("沒有要改的欄位")
    if errors:
        return "", errors
    s = rec.spec
    row = {"brand": s.brand or "", "model": s.model or "", "note": note, "exclude": "是" if exclude else ""}
    if s.size_inch and "size_inch" not in clean:
        row["match_size"] = f"{s.size_inch:g}"
    if s.res_w and s.res_h and "res" not in clean:
        row["match_res"] = f"{s.res_w}x{s.res_h}"
    row.update(clean)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow([h for h, _ in corrections.SHEET_COLUMNS])
    w.writerow([row.get(f, "") for _, f in corrections.SHEET_COLUMNS])
    text = buf.getvalue()
    items, errs = corrections.parse_rows(list(csv.reader(io.StringIO(text))), "網頁更正")
    errors += errs
    for it in items:
        errors += corrections.validate(it)[1]
        if not corrections.matches(it, rec):
            errors.append("這筆更正對不到這個機型（品牌、機型或比對條件不符）")
    if not items:
        errors.append("沒有可以套用的更正")
    return text, errors


# ---------------------------------------------------------------- Batch 2B：更正預覽（I50）與類似機型提示（I97）


def _rank_value(rec: PanelRecord, metric: str):
    """和 rank_rows 一樣的取值方式（排行榜用的數值）。"""
    if metric == "ppi":
        v = rec.ppi
    elif metric == "usd":
        v = _price_usd(rec)
    elif metric == "contrast":
        v = contrast_ratio(rec.spec.contrast)
    else:
        v = getattr(rec.spec, metric, None)
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0 else None


ROW_STAT = {"sz": "尺寸", "t": "面板技術", "r": "解析度", "hz": "刷新率", "sdr": "SDR 亮度", "p3": "DCI-P3", "mk": "面板廠",
            "pm": "面板型號", "tc": "觸控", "usd": "美元價格", "done": "資料完整度"}
SIMILAR_INPUTS = {"sz", "t", "rw", "rh", "hz", "sdr", "p3"}


def correction_impact(snap: "Snapshot", rec: PanelRecord, text: str) -> dict:
    """I50：這筆更正（CSV 文字）送出後會影響哪些統計。只在紀錄複本上試算，不寫任何東西。

    判斷：在複本上套用 → 比較套用前後的欄位、查找列（model_row）、排行榜數值、相似機型的輸入；有變的才列。
    排除（不列入報告）＝整款從查找、排行、比較、分析、週報拿掉。數值都沒變時，只有出處改成人工更正。"""
    items, errs = corrections.parse_rows(list(csv.reader(io.StringIO(text))), "預覽")
    stats, changes = [], {}
    for it in items:
        if it.get("exclude"):
            return {"exclude": True, "changes": [], "errors": errs,
                    "stats": ["查找 /search：這款不再列出", "排行榜 /rank：這款移出所有排行", "並排比較 /compare：這款不能再加入",
                              "分析 /analysis：這款不再計入季度趨勢、交叉分析等統計", "市場訊號 /signals：這款的機型訊號不再列出",
                              "週報：這款不再列入", "機型頁：可信度改為待確認（E）"]}
        after, ch, e = corrections.simulate(rec, it)
        errs += e
        changes.update(ch)
        if not ch:
            continue
        for f in ch:
            stats.append(f"機型頁 /model：「{report.FIELD_LABELS.get(f, f)}」欄位（出處改為人工更正）")
        stats.append("機型頁 /model：規格時間軸新增一筆「人工更正」")
        stats.append("市場訊號 /signals：新增一則「規格更新」訊號")
        stats.append("週報：「規格更新」會列出這筆人工更正")
        b, a = model_row(rec), model_row(after)
        cols = [lab for k, lab in ROW_STAT.items() if b.get(k) != a.get(k)]
        if cols or b.get("x") != a.get("x"):
            stats.append("查找 /search：" + ("、".join(cols) if cols else "全文搜尋") + (" 篩選與欄位" if cols else ""))
        if rec.confidence != Confidence.E:
            ranks = [m[1] for m in RANK_METRICS if _rank_value(rec, m[0]) != _rank_value(after, m[0])]
            if ranks:
                stats.append("排行榜 /rank：" + "、".join(ranks) + ("（D 傳聞只在勾選含傳聞時出現）"
                                                                   if rec.confidence == Confidence.D else ""))
        stats.append("並排比較 /compare：" + "、".join(report.FIELD_LABELS.get(f, f) for f in ch) + " 列")
        if any(b.get(k) != a.get(k) for k in SIMILAR_INPUTS):
            stats.append("機型頁 /model：相似機型（其他機型頁的相似推薦也可能變）")
        if b.get("usd") != a.get("usd"):
            stats.append("機型頁 /model：同價位機型")
        if cols:
            stats.append("分析 /analysis：用到" + "、".join(cols) + "的統計（季度趨勢、品牌 × 面板廠、交叉分析等）")
    return {"exclude": False, "errors": errs, "stats": list(dict.fromkeys(stats)),
            "changes": [{"f": f, "label": report.FIELD_LABELS.get(f, f), "old": report._fmt(o) or "—",
                         "new": report._fmt(n) or "—"} for f, (o, n) in changes.items()]}


def find_models_by_name(snap: "Snapshot", text: str, limit: int = 20) -> list[dict]:
    """DI-110：更正預覽用名稱找機型。每個字都要出現在「品牌 機型 尺寸 技術」裡（不分大小寫）；E 不列。"""
    words = [w for w in re.split(r"\s+", (text or "").casefold()) if w]
    if not words:
        return []
    out = []
    for r in sorted(snap.rows, key=lambda r: (str(r.get("b", "")).casefold(), str(r.get("m", "")).casefold())):
        hay = f"{r.get('b', '')} {r.get('m', '')} {_num(r.get('sz'))} {r.get('t', '')}".casefold()
        if all(w in hay for w in words):
            out.append({"key": r["k"], "label": f"{r.get('b', '')} {r.get('m', '')}".strip(),
                        "screen": " ".join(x for x in [f"{_num(r.get('sz'))}\"" if r.get("sz") else "", r.get("t", ""), r.get("r", "")] if x)})
            if len(out) >= limit:
                break
    return out


def preview_csv(rec: PanelRecord, field_: str, value: str) -> tuple[str, list[str]]:
    """/corrections 預覽表單：一個欄位、一個值 → 和機型頁一樣的更正 CSV（只拿來試算，不存）。"""
    if field_ not in {f for _, f in EDIT_FIELDS}:
        return "", ["沒有這個欄位"]
    return correction_csv(rec, {field_: value}, False, "預覽（未送出）")


# 更正頁建議清單（1.22.0）：原生 <datalist>，仍可自由輸入。建議值只從既有資料與允許值來，不改更正存檔格式。
SUGGEST_VALUE_CAP = 40
SUGGEST_MODEL_CAP = 1500
SUGGEST_NOTE_CAP = 30
SUGGEST_URL_CAP = 20
SUGGEST_KW_CAP = 400
COMMON_CORRECTION_NOTES = ["官網規格頁", "評測文章", "面板廠規格書", "供應商回覆", "實機量測"]
FIELD_ENUMS = {
    "touch": ["是", "否"],
    "panel_tech": ["IPS LCD", "VA LCD", "Mini LED LCD", "OLED", "Tandem OLED"],
    "surface": ["AG", "AGLR", "AR", "BV", "BV+AR"],
    "dimming": ["DC", "PWM", "混合"],
    "backplane": ["a-Si", "Oxide", "LTPS", "LTPO"],
    "price_currency": ["USD", "TWD", "CNY", "EUR", "JPY", "GBP", "KRW", "INR"],
}
FIELD_PLACEHOLDERS = {
    "panel_maker": "例如 BOE",
    "panel_model": "例如面板料號",
    "panel_tech": "例如 OLED",
    "size_inch": "例如 14（吋）",
    "res": "例如 2560x1600",
    "refresh_hz": "例如 120（Hz）",
    "response_ms": "例如 3（ms）",
    "sdr_nits": "例如 400（nits）",
    "hdr_peak_nits": "例如 600（nits）",
    "dci_p3_pct": "例如 100（%）",
    "srgb_pct": "例如 100（%）",
    "adobe_rgb_pct": "例如 90（%）",
    "ntsc_pct": "例如 72（%）",
    "surface": "例如 AG",
    "touch": "是／否",
    "backplane": "例如 LTPS",
    "color_depth_desc": "例如 10-bit",
    "dimming": "例如 PWM",
    "pwm_hz": "例如 1920（Hz）",
    "price": "例如 1299",
    "price_currency": "例如 USD",
}


def _suggest_ok(v, maxlen: int = 200) -> bool:
    v = str(v or "").strip()
    return bool(v) and len(v) <= maxlen and "\n" not in v and "\r" not in v and not v.startswith(_BAD_LEAD)


def correction_model_options(snap: "Snapshot", limit: int = SUGGEST_MODEL_CAP) -> list[dict]:
    """更正預覽「機型」建議：品牌＋機型當顯示文字，key 當送出值。E 不列。"""
    recs = [r for r in snap.records.values() if r.confidence != Confidence.E]
    recs.sort(key=lambda r: ((r.spec.brand or "").casefold(), (r.spec.model or "").casefold(), r.key))
    out = []
    for r in recs:
        bits = []
        if r.spec.size_inch:
            bits.append(f'{_num(r.spec.size_inch)}"')
        if r.spec.panel_tech:
            bits.append(str(r.spec.panel_tech))
        if r.spec.res_w and r.spec.res_h:
            bits.append(f"{r.spec.res_w}x{r.spec.res_h}")
        out.append({"key": r.key, "label": _rec_label(r), "screen": " ".join(bits)})
        if len(out) >= limit:
            break
    return out


def correction_value_options(snap: "Snapshot", cap: int = SUGGEST_VALUE_CAP) -> dict[str, list[str]]:
    """每個可更正欄位的新值建議：允許值在前，其餘依出現次數由多到少，最多 cap 個，最後一定有「清空」。"""
    counts = {f: Counter() for _, f in EDIT_FIELDS}
    for rec in snap.records.values():
        for f, v in edit_values(rec).items():
            v = str(v or "").strip()
            if _suggest_ok(v):
                counts[f][v] += 1
    out = {}
    for _, f in EDIT_FIELDS:
        picked = []
        for v in FIELD_ENUMS.get(f, []):
            if _suggest_ok(v) and v not in picked:
                picked.append(v)
        for v, _n in counts[f].most_common():
            if v not in picked:
                picked.append(v)
            if len(picked) >= cap:
                break
        picked = picked[:cap]
        if "清空" not in picked:
            picked.append("清空")
        out[f] = picked
    return out


def correction_note_options(pending: list[dict], records, cap: int = SUGGEST_NOTE_CAP) -> list[str]:
    """來源說明建議：常用來源＋先前用過的說明。"""
    out, seen = [], set()

    def add(v):
        v = str(v or "").strip()
        if _suggest_ok(v) and v not in seen:
            seen.add(v)
            out.append(v)

    for n in COMMON_CORRECTION_NOTES:
        add(n)
    for p in pending or []:
        add(p.get("note"))
        if len(out) >= cap:
            return out[:cap]
    for rec in records:
        for fs in (getattr(rec, "field_sources", None) or {}).values():
            if getattr(fs, "kind", "") == "manual":
                add(getattr(fs, "source", ""))
        if len(out) >= cap:
            break
    return out[:cap]


def correction_url_options(cmeta: dict, cap: int = SUGGEST_URL_CAP) -> list[str]:
    out, seen = [], set()
    for m in (cmeta or {}).values():
        u = correction_source_url((m or {}).get("source_url"))
        if u and u not in seen:
            seen.add(u)
            out.append(u)
        if len(out) >= cap:
            break
    return out


def correction_keyword_options(snap: "Snapshot", cap: int = SUGGEST_KW_CAP) -> list[str]:
    seen, out = set(), []
    recs = [r for r in snap.records.values() if r.confidence != Confidence.E]
    recs.sort(key=lambda r: ((r.spec.brand or "").casefold(), (r.spec.model or "").casefold()))
    for r in recs:
        for v in (r.spec.model, _rec_label(r)):
            v = str(v or "").strip()
            if _suggest_ok(v, 80) and v not in seen:
                seen.add(v)
                out.append(v)
            if len(out) >= cap:
                return out
    return out


# ---------------------------------------------------------------- Wave 5B：更正來源（I47）、批次（I48）、還原（I49）、可信度原因（I52）、這筆抓錯（I96）

SOURCE_URL_MAX = 500
BATCH_MAX = 100          # 一次批次更正最多幾台
BATCH_CANDIDATES = 200   # 候選清單最多列幾台
EDIT_LABEL = {f: h for h, f in EDIT_FIELDS}
CONF_MEANING = {"A": "官方（品牌官網、新聞稿、規格表）", "B": "實測（評測、拆機）", "C": "媒體報導",
                "D": "傳聞（未證實）", "E": "待確認（不列進週報）"}
FIX_ALIAS = {"res_w": "res", "res_h": "res"}


def correction_source_url(v) -> str:
    """I47：更正附的來源網址。只有 http:// 或 https:// 開頭（且一行、不含空白與引號）才存成連結；其他回空字串。"""
    v = str(v or "").strip()
    if not v or len(v) > SOURCE_URL_MAX or any(c in v for c in " \t\r\n\"'<>\\"):
        return ""
    return archive.safe_url(v)


def _rec_label(rec: PanelRecord) -> str:
    return f"{rec.spec.brand or ''} {rec.spec.model or ''}".strip()


def store_correction(state: State, rec: PanelRecord, text: str, note: str, source_url: str = "") -> str:
    """把一筆已驗證的更正 CSV 存成 NAS 網頁更正（pending.json＋corrections/<name>.csv；和機型頁送出的存法相同）。回傳 csv 檔名。"""
    stamp = datetime.now(TZ).strftime("%Y%m%d-%H%M%S")
    with state.lock:
        rows = state.pending()
        used = {p.get("csv") for p in rows}
        name = f"web-{stamp}-{secrets.token_hex(2)}.csv"
        while name in used or (state.root / "corrections" / name).exists():  # 批次同一秒存多筆：檔名不可重複
            name = f"web-{stamp}-{secrets.token_hex(2)}.csv"
        rows.append({"csv": name, "key": rec.key, "label": _rec_label(rec), "created": now_utc().isoformat(),
                     "csv_text": text, "status": "nas", "note": str(note or "")[:200]})
        state.save_pending(rows)
        (state.root / "corrections" / name).write_text("﻿" + text, encoding="utf-8")
        url = correction_source_url(source_url)
        if url:
            state.set_correction_meta(name, {"source_url": url})
    return name


def batch_brands(snap: "Snapshot") -> list[str]:
    return sorted({r.spec.brand for r in snap.records.values() if r.spec.brand and r.confidence != Confidence.E}, key=str.lower)


def batch_candidates(snap: "Snapshot", brand: str, kw: str, f: str, limit: int = BATCH_CANDIDATES) -> list[dict]:
    """I48：批次更正的候選清單（品牌＋關鍵字篩選；關鍵字每個詞都要出現在品牌、機型或 key 裡）。沒給條件就不列。"""
    brand, toks = (brand or "").strip().lower(), (kw or "").lower().split()
    if not brand and not toks:
        return []
    out = []
    for r in sorted(snap.records.values(), key=lambda r: ((r.spec.brand or "").lower(), (r.spec.model or "").lower(), r.key)):
        if r.confidence == Confidence.E or (brand and (r.spec.brand or "").lower() != brand):
            continue
        hay = f"{r.spec.brand or ''} {r.spec.model or ''} {r.key}".lower()
        if any(t not in hay for t in toks):
            continue
        out.append({"key": r.key, "label": _rec_label(r), "cur": edit_values(r).get(f, "") if f in EDIT_LABEL else ""})
        if len(out) >= limit:
            break
    return out


def batch_preview(snap: "Snapshot", keys: list[str], f: str, v: str, note: str) -> dict:
    """I48：批次更正預覽（不寫入）。每台：舊值 → 新值，並用和機型頁同一套 correction_csv 驗證。ok＝全部可套用。"""
    errors = []
    v, note = str(v or "").strip(), str(note or "").strip()
    keys = list(dict.fromkeys(str(k) for k in keys if k))
    if f not in EDIT_LABEL:
        errors.append("請選要改的欄位")
    if not v:
        errors.append("請填新值（填「清空」＝確認原本的數值錯了、保持空白）")
    if not keys:
        errors.append("請至少勾選一台機型")
    if len(keys) > BATCH_MAX:
        errors.append(f"一次最多 {BATCH_MAX} 台")
    rows = []
    if not errors:
        for k in keys:
            rec = snap.records.get(k)
            if not rec:
                rows.append({"key": k, "label": k, "old": "", "new": v, "error": "找不到這個機型", "text": ""})
                continue
            text, errs = correction_csv(rec, {f: v}, False, note)
            rows.append({"key": k, "label": _rec_label(rec), "old": edit_values(rec).get(f, "") or "（空白）", "new": v,
                         "error": "；".join(errs), "text": text})
    return {"f": f, "flabel": EDIT_LABEL.get(f, f), "v": v, "note": note, "rows": rows, "errors": errors,
            "ok": bool(rows) and not errors and all(not r["error"] for r in rows)}


def confidence_reasons(rec: PanelRecord, flags: list | None = None) -> dict:
    """I52：機型頁可信度標籤點開後的依據（只整理既有資料：出處網域／來源數、佐證、人工更正、查核提醒）。"""
    lv = getattr(rec.confidence, "value", "") or ""
    fs = getattr(rec, "field_sources", None) or {}
    auto = [s for s in fs.values() if getattr(s, "kind", "") != "manual"]
    urls = [archive.safe_url(getattr(s, "url", "")) for s in auto] + [archive.safe_url(getattr(rec, "source_url", ""))]
    hosts = sorted({(urlsplit(u).hostname or "").lower() for u in urls if u} - {""})
    labels = sorted({str(getattr(s, "label", "") or "") for s in auto} - {""})
    reasons = []
    if hosts:
        reasons.append(f"不同出處網域 {len(hosts)} 個：" + "、".join(hosts[:6]) + ("…" if len(hosts) > 6 else ""))
    if labels:
        reasons.append(f"欄位出處 {len(labels)} 個：" + "、".join(labels[:6]) + ("…" if len(labels) > 6 else ""))
    corr = [f for f, v in (getattr(rec, "corroborated", None) or {}).items() if v]
    if corr:
        reasons.append(f"{len(corr)} 個欄位有其他來源數值一致：" + "、".join(report.FIELD_LABELS.get(f, f) for f in corr[:6]))
    manual = [f for f, s in fs.items() if getattr(s, "kind", "") == "manual"]
    if manual:
        reasons.append(f"有人工更正 {len(manual)} 個欄位：" + "、".join(report.FIELD_LABELS.get(f, f) for f in manual[:6]))
    if flags:
        reasons.append(f"查核提醒 {len(flags)} 則（見下方「查核提醒」）")
    return {"level": lv, "label": getattr(rec.confidence, "label", lv), "meaning": CONF_MEANING.get(lv, ""), "reasons": reasons}


def fix_target(raw) -> dict | None:
    """I96：/model?fix=<欄位> → 更正表單要標示的欄位。_all＝整筆；不是可更正欄位的只顯示說明。只讀，不寫任何資料。"""
    raw = str(raw or "").strip()[:40]
    if not raw or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", raw):
        return None
    if raw == "_all":
        return {"f": "", "label": "整筆資料", "editable": False, "all": True}
    f = FIX_ALIAS.get(raw, raw)
    if f in EDIT_LABEL:
        return {"f": f, "label": EDIT_LABEL[f], "editable": True, "all": False}
    if raw in report.FIELD_LABELS:
        return {"f": "", "label": report.FIELD_LABELS[raw], "editable": False, "all": False}
    return None


def manual_rules(snap: "Snapshot") -> list[dict]:
    """I97：既有更正（repo 更正檔與 NAS 網頁更正，都已在快照套用）→ 規則「某機型某欄位 原值 → 新值」。
    原值取自規格時間軸的人工更正事件；沒有事件（例如早就套用過）時原值不明。"""
    rules, have = [], set()
    for key, evs in (snap.events or {}).items():
        for e in evs:
            if e.get("tag") != "人工更正":
                continue
            for f, (o, n) in (e.get("raw") or {}).items():
                rules.append({"key": key, "field": f, "old": o, "new": n, "old_known": True})
                have.add((key, f))
    for key, rec in snap.records.items():
        for f, fs in rec.field_sources.items():
            if fs.kind == "manual" and (key, f) not in have and f in corrections.PanelSpec.model_fields:
                rules.append({"key": key, "field": f, "old": None, "new": getattr(rec.spec, f, None), "old_known": False})
                have.add((key, f))
    return rules


def correction_hints(snap: "Snapshot") -> list[dict]:
    out = []
    for h in corrections.rule_hints(manual_rules(snap), list(snap.records.values())):
        h = dict(h, flabel=report.FIELD_LABELS.get(h["field"], h["field"]), cur_txt=report._fmt(h["cur"]) or "—",
                 old_txt=report._fmt(h["old"]) or "—" if h["old_known"] else "不明", new_txt=report._fmt(h["new"]) or "—")
        edit = next((f for _, f in EDIT_FIELDS if f == h["field"]), None)
        if h["field"] in ("res_w", "res_h"):
            edit = "res"
        h["edit"] = edit or ""
        if edit == "res":
            r = snap.records.get(h["from_key"])
            h["pv"] = f"{r.spec.res_w}x{r.spec.res_h}" if r and r.spec.res_w and r.spec.res_h else ""
        elif edit == "touch":
            h["pv"] = "是" if h["new"] is True else ("否" if h["new"] is False else "")
        else:
            h["pv"] = "" if h["new"] is None else str(_num(h["new"]))
        out.append(h)
    return out


GITHUB_API = "https://api.github.com"
PR_BRANCH_PREFIX = "corrections/web-"
_CSV_NAME = re.compile(r"web-[0-9]{8}-[0-9]{6}-[0-9a-f]{4}\.csv")


def push_to_github(settings: Settings, name: str, text: str, label: str) -> dict:
    """把一個更正 CSV 放到新的 corrections/web-* 分支，再開 Pull Request 請 Wei Che 手動合併（不直接寫 main）。

    步驟：讀 main 的 commit → 從 main 建分支 corrections/web-<時間>-<亂數> → 在分支上建立 CSV → 開 PR（base=main）。
    權杖：只限本 repo 的 fine-grained token（github_pat_*），需要 Contents: Read and write 和 Pull requests: Read and write。
    """
    if not settings.github_token:
        return {"ok": False, "error": "NAS 沒有設定 WEB_GITHUB_TOKEN，請下載 CSV 自己上傳，或回覆週報信附上"}
    if not settings.github_token.startswith("github_pat_"):
        return {"ok": False, "error": "WEB_GITHUB_TOKEN 不是 fine-grained 權杖（github_pat_ 開頭），沒有送出"}
    if not _CSV_NAME.fullmatch(name or ""):
        return {"ok": False, "error": "更正檔名格式不對，沒有送出"}
    import httpx
    repo = settings.github_repo
    headers = {"Authorization": f"Bearer {settings.github_token}", "Accept": "application/vnd.github+json",
               "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "panel-radar-web"}
    branch = PR_BRANCH_PREFIX + name[len("web-"):-len(".csv")]

    def call(method: str, path: str, body: dict | None = None):
        return httpx.request(method, f"{GITHUB_API}/repos/{repo}{path}", json=body, timeout=30, headers=headers)

    try:
        r = call("GET", "/git/ref/heads/main")
        if r.status_code != 200:
            return {"ok": False, "error": _gh_error(r.status_code, "讀取 main")}
        base_sha = ((r.json() or {}).get("object") or {}).get("sha") or ""
        if not re.fullmatch(r"[0-9a-f]{40}", base_sha):
            return {"ok": False, "error": "GitHub 回的 main commit 格式不對，沒有送出"}
        r = call("POST", "/git/refs", {"ref": f"refs/heads/{branch}", "sha": base_sha})
        if r.status_code == 422:  # 同一秒重送：分支名已存在，換一個亂數
            branch = f"{branch}-{secrets.token_hex(2)}"
            r = call("POST", "/git/refs", {"ref": f"refs/heads/{branch}", "sha": base_sha})
        if r.status_code != 201:
            return {"ok": False, "error": _gh_error(r.status_code, "建立分支")}
        body = {"message": f"corrections: 網頁更正 {label}"[:120], "branch": branch,
                "content": base64.b64encode(("\ufeff" + text).encode("utf-8")).decode()}
        r = call("PUT", f"/contents/corrections/{quote(name)}", body)
        if r.status_code not in (200, 201):
            return {"ok": False, "error": _gh_error(r.status_code, "寫入分支") + f"（分支 {branch} 留在 GitHub，可刪除）"}
        commit = (((r.json() or {}).get("commit") or {}).get("sha") or "")[:7]
        pr_body = (f"NAS 網頁版送出的人工更正：{label}。\n\n"
                   "檔案：`corrections/" + name + "`。合併到 main 後，下次蒐集或週報才會套用。\n"
                   "請先看內容再合併；不要的話直接關閉這個 PR 並刪除分支。")
        r = call("POST", "/pulls", {"title": f"corrections: 網頁更正 {label}"[:120], "head": branch,
                                   "base": "main", "body": pr_body})
        if r.status_code != 201:
            return {"ok": False, "error": _gh_error(r.status_code, "開 Pull Request")
                    + f"（分支 {branch} 已有這個檔案，可在 GitHub 手動開 PR 或刪除分支）"}
        pr = r.json() or {}
        return {"ok": True, "commit": commit, "branch": branch, "pr": pr.get("number"),
                "pr_url": pr.get("html_url") or ""}
    except Exception as exc:
        return {"ok": False, "error": f"連不到 GitHub：{type(exc).__name__}"}


def _gh_error(status: int, step: str) -> str:
    msg = {401: "權杖無效或過期", 403: "權杖權限不夠（需要 Contents 和 Pull requests 都是 Read and write）",
           404: "找不到 repo 或分支（權杖沒有這個 repo 的權限）", 409: "GitHub 衝突，稍後再試",
           422: "GitHub 不接受這個請求（分支或檔名已存在，或 PR 已開過）"}.get(status, f"GitHub 回 {status}")
    return f"{step}失敗：{msg}"


# ---------------------------------------------------------------- 網頁


class App:
    def __init__(self, settings: Settings, cfg: dict):
        self.settings = settings
        self.cfg = cfg
        self.state = State(settings.state_dir)
        self.inno = innovation.Store(settings.state_dir)  # 只在 NAS 的 web-state
        self.sub = submission.Store(settings.state_dir)  # 面板填報：只在 NAS 的 web-state，不進 git
        self.auth = Auth(settings.password, self.state, settings.cookie_secure)
        self.snap: Snapshot | None = None
        self.build_lock = threading.Lock()
        self.restart_requested = False
        self.env = Environment(loader=FileSystemLoader(str(HERE / "templates" / "web")),
                               autoescape=select_autoescape(default=True, default_for_string=True))
        self.env.filters["pct"] = lambda v: "" if v is None else f"{v * 100:.0f}%"
        self.env.filters["num"] = _num
        self.env.filters["tw"] = tw
        self.env.filters["subcell"] = lambda v: "" if v is None else ("、".join(map(str, v)) if isinstance(v, list) else v)
        self.env.globals["getp"] = submission.get_path
        # 靜態檔換版就換網址，瀏覽器快取 1 小時也不會拿到舊的 app.js
        static_v = hashlib.sha256(b"".join(p.read_bytes() for p in sorted(STATIC.glob("*")) if p.is_file())).hexdigest()[:10]
        self.env.globals.update(version=WEB_VERSION, safe_url=archive.safe_url, static_v=static_v,
                                # DI-113：每頁帶一份 NAS 上的設定（JSON 資料區塊），app.js 一開頁就同步進瀏覽器，不用多等一次連線
                                user_prefs=lambda: _json_script({"prefs": self.state.prefs(), "labels": PREF_KEYS}))

    # 資料 ---------------------------------------------------------------
    def rebuild(self) -> Snapshot:
        with self.build_lock:
            t = time.time()
            self.snap = build_snapshot(self.settings, self.state, self.cfg)
            try:
                moved = self.state.migrate_model_notes(self.snap)
                if moved:
                    log.info("機型 key 變了：%d 則筆記搬到現在的紀錄", moved)
            except Exception as exc:  # 筆記搬家失敗不影響網頁
                log.warning("筆記搬家失敗：%s", type(exc).__name__)
            log.info("網頁資料已更新：%d 款機型、%d 期週報，%.1f 秒", len(self.snap.rows), len(self.snap.issues), time.time() - t)
            return self.snap

    def sync(self, reason: str = "排程") -> dict:
        if not self.settings.git_sync:
            res = {"changed": False, "code_changed": False, "commit": git_head(self.settings.repo_dir), "error": "",
                   "note": "這台沒開 git 同步（WEB_GIT_SYNC=0）"}
        else:
            try:
                res = git_sync(self.settings.repo_dir, self.state.root)
            except Exception as exc:
                res = {"changed": False, "code_changed": False, "error": f"同步失敗：{type(exc).__name__}"}
        res.update(at=now_utc().isoformat(), reason=reason)
        notes = [n for n in [res.get("note", "")] + startup_notes(self.settings.repo_dir, self.state.root) if n]
        if notes:
            res["note"] = "；".join(dict.fromkeys(notes))
        self.state.save_sync(res)
        if res.get("code_changed"):
            self.restart_requested = True
        elif res.get("changed") or self.snap is None:
            self.rebuild()
        return res

    def background(self):
        reload_flag = self.state.root / ".reload"
        next_sync = time.time() + self.settings.sync_hours * 3600
        while True:
            time.sleep(5)
            try:
                if reload_flag.exists():
                    what = reload_flag.read_text(encoding="utf-8").strip()
                    reload_flag.unlink(missing_ok=True)
                    if what == "restart":
                        self.restart_requested = True
                    else:
                        self.rebuild()
                if time.time() >= next_sync:
                    next_sync = time.time() + self.settings.sync_hours * 3600
                    self.sync()
                if self.restart_requested:
                    log.info("程式有新版，重新啟動網頁服務")
                    mark_boot_ok(self.state.root, repo=None)  # 自己要求的重開不算啟動失敗（DI-083）
                    time.sleep(1)
                    os._exit(3)  # docker 的 restart: unless-stopped 會用新程式重開
            except Exception:
                log.exception("背景工作失敗")

    # 頁面 ---------------------------------------------------------------
    def render(self, name: str, **ctx) -> bytes:
        snap = self.snap
        un = unseen_for(self.state, snap) if snap else {"count": 0}
        sync = self.state.sync_info()
        html = self.env.get_template(name).render(snap=snap, unseen_count=un["count"], sync=sync, settings=self.settings,
                                                  sync_at=tw(sync.get("at")), nav_main=NAV_MAIN, nav_more=NAV_MORE,
                                                  nav_tabs=NAV_TABS, nav_tab_more=NAV_TAB_MORE,
                                                  nav_all=_json_script({"items": NAV_ALL, "default": NAV_DEFAULT,
                                                                        "unseen": un["count"]}), **ctx)
        return html.encode("utf-8")


_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
_DEFAULT_PORTS = {"http": 80, "https": 443}


def _parse_origin(value: str):
    """把 Origin 解析成 (scheme, hostname, 有效埠)；不合法回 None。不丟例外。"""
    try:
        if not value or "*" in value:
            return None
        parts = urlsplit(value.strip())
        scheme = parts.scheme.lower()
        if scheme not in _DEFAULT_PORTS or "@" in parts.netloc or not parts.hostname:
            return None
        if parts.path not in ("", "/") or parts.query or parts.fragment:
            return None
        port = parts.port if parts.port is not None else _DEFAULT_PORTS[scheme]
        return scheme, parts.hostname.lower(), port
    except ValueError:
        return None


def _origin_key(scheme: str, hostname: str, port: int) -> str:
    h = f"[{hostname}]" if ":" in hostname else hostname
    return f"{scheme}://{h}" + ("" if port == _DEFAULT_PORTS[scheme] else f":{port}")


def _parse_host(raw: str):
    """把 Host / X-Forwarded-Host 的值解析成 (hostname, 明寫的埠或 None)；不合法回 None。"""
    try:
        raw = (raw or "").strip()
        if not raw or "@" in raw or any(c in raw for c in "/?#\\ "):
            return None
        parts = urlsplit("//" + raw)
        if not parts.hostname:
            return None
        return parts.hostname.lower(), parts.port
    except ValueError:
        return None


def _allowed_origins(env_value: str) -> set[str]:
    out = set()
    for item in (env_value or "").split(","):
        item = item.strip().rstrip("/")
        if not item or "*" in item:
            continue
        parsed = _parse_origin(item)
        if parsed:
            out.add(_origin_key(*parsed))
    return out


def same_origin_ok(origin: str | None, xf_host: str | None, host: str | None,
                   xf_port: str | None = None, allowed_env: str = "") -> bool:
    """CSRF 來源檢查。全部是完整主機名／來源的相等比對，不用萬用字元、不比後綴或子字串。"""
    if not origin:
        return True
    try:
        if "@" in origin:
            return False
        o = _parse_origin(origin)
        if not o:
            return False
        o_scheme, o_host, o_port = o
        netloc = urlsplit(origin.strip()).netloc
        # (a) 原本的完全相符
        host_hdr = xf_host or host or ""
        if host_hdr and netloc.lower() == host_hdr.strip().lower():
            return True
        # (b) 主機名相等 + 埠（有寫才比）
        cand = None
        from_xfh = False
        if xf_host:
            cand = _parse_host(xf_host.split(",", 1)[0])
            from_xfh = True
        elif host:
            h = _parse_host(host)
            if h and h[0] not in _LOOPBACK_HOSTS:
                cand = h
        if cand and cand[0] == o_host:
            ok = cand[1] is None or cand[1] == o_port  # 代理常把埠拿掉（Tailscale Serve），沒寫埠不比；同主機別的埠由 Sec-Fetch-Site 擋
            if ok and from_xfh and xf_port is not None:
                p = xf_port.split(",", 1)[0].strip()
                ok = p.isascii() and p.isdigit() and 1 <= int(p) <= 65535 and int(p) == o_port
            if ok:
                return True
        # (c) WEB_ALLOWED_ORIGINS 精確清單
        return _origin_key(o_scheme, o_host, o_port) in _allowed_origins(allowed_env)
    except (ValueError, TypeError):
        return False


SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
                               "connect-src 'self'; frame-ancestors 'none'; form-action 'self'; base-uri 'none'",
    "X-Content-Type-Options": "nosniff", "Referrer-Policy": "same-origin", "X-Frame-Options": "DENY",
    "X-Robots-Tag": "noindex, nofollow, noarchive", "Cache-Control": "no-store",
}
STATIC_TYPES = {".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml",
                ".png": "image/png", ".webmanifest": "application/manifest+json"}


def make_handler(app: App):
    class Handler(BaseHTTPRequestHandler):
        server_version = "panel-radar-web"
        sys_version = ""

        def log_message(self, fmt, *args):
            return  # 不寫存取紀錄

        def _send(self, code: int, body: bytes = b"", ctype: str = "text/html; charset=utf-8", extra: dict | None = None):
            self.send_response(code)
            for k, v in SECURITY_HEADERS.items():
                self.send_header(k, v)
            self.send_header("Content-Type", ctype)
            if len(body) >= GZIP_MIN and ctype.split(";")[0] in GZIP_TYPES \
                    and "gzip" in (self.headers.get("Accept-Encoding") or "").lower():
                body = gzip.compress(body, compresslevel=6, mtime=0)  # 查找頁 400 KB → 約 50 KB，手機走 Tailscale 快很多
                self.send_header("Content-Encoding", "gzip")
                self.send_header("Vary", "Accept-Encoding")
            self.send_header("Content-Length", str(len(body)))
            for k, v in (extra or {}).items():
                for one in (v if isinstance(v, list) else [v]):  # 兩個 Set-Cookie 要分開送
                    self.send_header(k, one)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _json(self, code: int, obj) -> None:
            self._send(code, json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8"), "application/json; charset=utf-8")

        def _redirect(self, to: str, extra: dict | None = None):
            self._send(303, b"", extra={"Location": to} | (extra or {}))

        def _body(self, limit: int = 65536) -> bytes:
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                raise ValueError("Content-Length 不對") from None
            if n < 0:  # DI-074：負數會讓 rfile.read(-1) 一直讀到連線關掉
                raise ValueError("Content-Length 不對")
            if n > limit:
                raise ValueError("太大")
            return self.rfile.read(n) if n else b""

        def _authed(self) -> bool:
            return app.auth.check(self.headers.get("Cookie"), self._external())

        def _client(self) -> str:
            # 服務只聽 127.0.0.1（docker 只對本機開埠），進來的都經過 Tailscale；它把真正的來源加在 X-Forwarded-For 最後面
            xff = [x.strip() for x in (self.headers.get("X-Forwarded-For") or "").split(",") if x.strip()]
            return xff[-1] if xff else self.client_address[0]

        def _direct_local(self) -> bool:
            # 沒經過代理、直接從本機連進來（NAS 上的指令、測試）：沒有 X-Forwarded-*／Funnel 標頭，來源是 127.0.0.1
            if any(self.headers.get(h) for h in ("X-Forwarded-For", "X-Forwarded-Host", "Tailscale-Funnel-Request")):
                return False
            return self.client_address[0] in _LOOPBACK_HOSTS

        def _login_page(self, code: int, error: str):
            # 外網看不到版本號（DI-072）
            return self._send(code, app.env.get_template("login.html").render(
                error=error, version="" if self._external() else WEB_VERSION).encode("utf-8"))

        def _external(self) -> bool:
            # Tailscale Funnel（外網）轉進來的請求帶 Tailscale-Funnel-Request；tailnet 裡的不帶
            return bool((self.headers.get("Tailscale-Funnel-Request") or "").strip())

        def _same_origin(self) -> bool:
            # 瀏覽器自己加的 Sec-Fetch-Site（網頁的程式改不了，代理也不會動）：same-origin 就是同一個網站送的。
            # Tailscale Serve 等代理把 Host 改成 127.0.0.1、或 Chrome 送 Origin: null 時，靠這個也能判斷；
            # 其他值（cross-site、same-site、none）或沒有這個標頭，照原本的 Origin 與 Host 比對。
            sfs = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
            if sfs == "same-origin":
                return True
            if sfs in ("cross-site", "same-site"):
                # DI-073：瀏覽器說是別的網站送的 → 擋。DI-098（12-29）：有 Origin 也擋——同一台 NAS 別的埠的服務
                # （小手畫畫、投資）是 same-site，代理把埠拿掉時 Origin 和 Host 比得過，以前會被放行
                return False
            if not self.headers.get("Origin") and not sfs and not self._direct_local():
                # DI-073（12-29）：經過代理（Tailscale）進來、兩個都沒有（不是瀏覽器、或很舊的瀏覽器）→ 擋；
                # 現在的瀏覽器送表單一定帶其中一個。NAS 本機直接連（沒有代理標頭）照舊放行，維運指令用得到。
                return False
            return same_origin_ok(self.headers.get("Origin"), self.headers.get("X-Forwarded-Host"),
                                  self.headers.get("Host"), self.headers.get("X-Forwarded-Port"),
                                  os.environ.get("WEB_ALLOWED_ORIGINS", ""))

        # 面板填報（submission.py；全部頁面都要登入，登入者就是審核者）---------
        def _submit_get(self, path: str, q: dict):
            sch = app.sub.schema
            view = q.get("view") if q.get("view") in ("approved", "pending", "rejected", "all") else "approved"
            recs = app.sub.records()
            shown = submission.apply_filters(submission.visible(recs, sch, view), sch, q)
            if path == "/submit":
                return self._send(200, app.render(
                    "submit.html", sch=sch, view=view, q=q, recs=shown, cols=submission.columns(sch),
                    filters=submission.filters(sch), active=any(q.get(k) for k in ["q"] + [f[0] for f in submission.filters(sch)]), queue=submission.visible(recs, sch, "pending"),
                    counts={s: len(submission.visible(recs, sch, s)) for s in ("approved", "pending", "rejected")},
                    ev=submission.eval_metrics(recs) if dict(submission.modules(sch)).get(submission.EVAL) else None,
                    qs="&".join(f"{quote(k)}={quote(v)}" for k, v in q.items() if v)))
            if path in ("/submit/new", "/submit/edit"):
                r = app.sub.get(q.get("id", "")) if path == "/submit/edit" else None
                if path == "/submit/edit" and r is None:
                    return self._send(404, "<p>找不到這筆資料。</p>".encode("utf-8"))
                mods = [(k, m) for k, m in submission.modules(sch) if k != submission.EVAL]
                evm = dict(submission.modules(sch)).get(submission.EVAL)
                return self._send(200, app.render("submit_edit.html", sch=sch, r=r or {}, core=submission.core_fields(sch, False),
                                                  mods=mods, evm=evm, extra_on=submission.extra_enabled(sch),
                                                  extra_max=(sch.get("extra_attributes") or {}).get("max_items", 30)))
            if path in ("/submit/export.csv", "/submit/export.json"):
                ext = path.rsplit(".", 1)[1]
                body = submission.to_csv(shown, sch) if ext == "csv" else submission.to_json(shown, sch)
                ctype = "text/csv; charset=utf-8" if ext == "csv" else "application/json; charset=utf-8"
                name = f"panel-submissions-{datetime.now(TZ).strftime('%Y%m%d')}.{ext}"
                return self._send(200, body.encode("utf-8"), ctype, {"Content-Disposition": f'attachment; filename="{name}"',
                                                                    "Cache-Control": "no-store"})
            return self._send(404, "<p>找不到這頁。</p>".encode("utf-8"))

        def _submit_post(self, path: str, data: dict):
            if path == "/api/submit/save":
                rec, errors = app.sub.save(data)  # status 一律不看請求：新的、改過的都是 pending
                return (200, {"ok": True, "id": rec["record_id"], "status": rec["core"]["status"]}) if rec else \
                    (400, {"ok": False, "error": "；".join(errors[:8]), "errors": errors})
            if path == "/api/submit/review":
                try:
                    r = app.sub.review(str(data.get("id", "")), str(data.get("status", "")), "網頁登入者", str(data.get("note", "")))
                except ValueError as exc:
                    return 400, {"ok": False, "error": str(exc)}
                return 200, {"ok": True, "status": r["core"]["status"]}
            if path == "/api/submit/eval":
                r, errors = app.sub.update_eval(str(data.get("id", "")), data.get("data") if isinstance(data.get("data"), dict) else {},
                                                bool(data.get("new_snapshot")))
                return (200, {"ok": True}) if r else (400, {"ok": False, "error": "；".join(errors), "errors": errors})
            if path == "/api/submit/import":
                try:
                    r = app.sub.import_records(data.get("records"), dry_run=data.get("dry_run") is not False)
                except ValueError as exc:
                    return 400, {"ok": False, "error": str(exc)}
                return 200, {"ok": True} | r
            return 404, {"ok": False, "error": "沒有這個功能"}

        # GET ---------------------------------------------------------------
        def do_HEAD(self):
            self.do_GET()

        def do_GET(self):
            try:
                self._get()
            except Exception:
                log.exception("頁面錯誤")
                self._send(500, "<p>這頁出錯了，請回首頁再試。</p>".encode("utf-8"))

        def _get(self):
            u = urlsplit(self.path)
            path, q = u.path, {k: v[0] for k, v in parse_qs(u.query).items()}
            if path == "/healthz":
                return self._json(200, {"ok": app.snap is not None})
            if path == "/version.json":
                s = app.snap
                authed = self._authed()
                if self._external() and not authed:  # DI-072（12-29）：外網沒登入只回 ok，版本與 commit 都不給
                    return self._json(200, {"ok": True})
                out = {"version": WEB_VERSION, "commit": s.commit if s else git_head(app.settings.repo_dir)}
                if authed:  # DI-072：資料時間、同步有沒有出錯只給登入的人看（版本和 commit 本來就公開在 repo）
                    sync = app.state.sync_info()
                    out |= {"data_at": s.data_at if s else "", "synced_at": tw(sync.get("at")), "sync_error": bool(sync.get("error"))}
                return self._json(200, out)
            if path.startswith("/static/"):
                name = path[len("/static/"):]
                p = (STATIC / name).resolve()
                if p.parent != STATIC.resolve() or not p.is_file() or p.suffix not in STATIC_TYPES:
                    return self._send(404, b"not found", "text/plain")
                body = p.read_bytes()
                self.send_response(200)
                for k, v in SECURITY_HEADERS.items():
                    if k != "Cache-Control":
                        self.send_header(k, v)
                self.send_header("Cache-Control", "max-age=3600")
                self.send_header("Content-Type", STATIC_TYPES[p.suffix])
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(body)
                return
            if path == "/login":
                return self._login_page(200, LOGIN_MESSAGES.get(q.get("e", ""), ""))
            if not self._authed():
                return self._redirect("/login")
            if path == "/logout":  # DI-098（12-29）：登出改成 POST；GET 只顯示一個登出按鈕，同主機別的服務放圖片連結也登不出你
                return self._send(200, ('<!doctype html><html lang="zh-Hant"><head><meta charset="utf-8">'
                                        '<meta name="viewport" content="width=device-width,initial-scale=1"><title>登出</title>'
                                        '<link rel="stylesheet" href="/static/app.css"></head><body><main class="login">'
                                        '<form method="post" action="/logout"><button type="submit">登出</button></form>'
                                        '<p><a href="/">回首頁</a></p></main></body></html>').encode("utf-8"))
            if path == "/submit" or path.startswith("/submit/"):
                return self._submit_get(path, q)
            snap = app.snap
            if snap is None:
                return self._send(503, "<p>資料準備中，約 10 秒後重新整理。</p>".encode("utf-8"))
            if path == "/":
                un = unseen_for(app.state, snap)
                latest = snap.issues[0] if snap.issues else None
                prefs, muted = app.state.watch_prefs(), app.state.muted_brands()
                wall = watch_items(snap, app.state.watches(), prefs)
                wg = q.get("wg", "")[:40]
                market = mute_signals(snap.market, muted)
                return self._send(200, app.render("home.html", un=un, latest=latest,
                                                  watched=filter_watch_group(wall, wg), wg=wg,
                                                  wgroups=watch_groups(wall, prefs) if wall else [],
                                                  group_names=WATCH_GROUPS + sorted({w["group"] for w in wall if w["group"]} - set(WATCH_GROUPS)),
                                                  muted=muted, mute_brands=sorted({r["b"] for r in snap.rows if r["b"]}, key=str.casefold),
                                                  newmodels=_json_script(new_model_rows(snap)), reswords=_json_script(RES_WORDS),
                                                  health=health_line(snap.last_run, app.state.sync_info(), checks=snap.checks),
                                                  top3=issue_top3(snap, latest["date"], app.state.watches()) if latest else [],
                                                  latest_seen=bool(latest) and ("issue:" + latest["date"]) in app.state.seen()["items"],
                                                  new_signals=signals.recent_count(market, 7),
                                                  market_top=sorted([s for s in market if s["age"] <= 7 and s["cat"] != "panel"],
                                                                    key=lambda s: (s["conf"] > "B", -s["id"]))[:5]))
            if path == "/signals":
                r = signals.query(mute_signals(snap.market, app.state.muted_brands()), q)
                back = "/signals" + (("?" + urlsplit(self.path).query) if urlsplit(self.path).query else "")
                rv = signals.review_view(snap.market, app.state.rumor_reviews())
                try:
                    rvp = max(1, int(q.get("rvp", "1")))
                except ValueError:
                    rvp = 1
                pages = max(1, -(-len(rv["overdue"]) // signals.REVIEW_PAGE))
                rvp = min(rvp, pages)
                keep = [(k, v) for k, v in parse_qsl(urlsplit(self.path).query) if k not in ("rvp", "rv", "rvo")]
                rv_base = "/signals?" + urlencode(keep + [("rvo", "1")])
                return self._send(200, app.render("signals.html", r=r, shown=r["items"][:300], cats=signals.CATS,
                                                  tags=signals.TAGS, tag_label=signals.TAG_LABEL,
                                                  conf_label=signals.CONF_LABEL, cat_tag=signals.CAT_TAG,
                                                  rv=rv, rv_page=rvp, rv_pages=pages, rv_per=signals.REVIEW_PAGE,
                                                  rv_base=rv_base[:600], rv_open=any(k in q for k in ("rv", "rvp", "rvo")),
                                                  review_label=signals.REVIEW_LABEL, back=back[:600],
                                                  rv_msg={"ok": "已記下標記", "clear": "已取消標記",
                                                          "bad": "只能標記目前列出的 D 傳聞"}.get(q.get("rv", ""), "")))
            if path == "/strategy":
                trade = strategy.load_tradeoff(app.settings.repo_dir / "config" / "tradeoff.yaml")
                return self._send(200, app.render("strategy.html", st=strategy.build(snap.market, trade)))
            if path == "/innovation":
                allc = app.inno.cards()
                arch = q.get("arch") == "1"
                fq, fst = q.get("q", "").strip()[:60], q.get("stage", "")
                cards = [c for c in allc if c.get("archived") == arch and (not fst or c.get("stage") == fst)
                         and (not fq or fq.lower() in json.dumps(c, ensure_ascii=False).lower())]
                cards.sort(key=lambda c: c.get("updated", ""), reverse=True)
                rising = [r["name"] for r in strategy.radar(snap.market) if r["d30"] > r["prev30"] and r["d30"] >= 2]
                return self._send(200, app.render("innovation.html", cards=cards, arch=arch, fq=fq, fst=fst,
                                                  stages=innovation.STAGES, n_arch=sum(1 for c in allc if c.get("archived")),
                                                  mx=innovation.matrix([c for c in allc if not c.get("archived")]),
                                                  prompts=innovation.prompts(now_utc().isocalendar()[1], rising)))
            if path in ("/innovation/new", "/innovation/edit"):
                if path == "/innovation/edit":
                    c = app.inno.get(q.get("id", ""))
                    if not c:
                        return self._send(404, app.render("msg.html", title="找不到", msg="找不到這張卡片。"))
                else:
                    src = innovation.safe_source(q.get("from", ""))
                    c = innovation.clean({"title": q.get("t", ""), "sources": [src] if src else []})
                    c["id"] = ""
                return self._send(200, app.render("innovation_edit.html", c=c, stages=innovation.STAGES, feas=innovation.FEAS))
            if path in ("/innovation/export.json", "/innovation/export.md", "/innovation/export.csv"):
                cards, ext = app.inno.cards(), path.rsplit(".", 1)[1]
                body = {"json": lambda: json.dumps({"version": 1, "cards": cards}, ensure_ascii=False, indent=1),
                        "md": lambda: innovation.to_md(cards), "csv": lambda: innovation.to_csv(cards)}[ext]()
                ctype = {"json": "application/json", "md": "text/markdown", "csv": "text/csv"}[ext] + "; charset=utf-8"
                name = f"innovations-{datetime.now(TZ).strftime('%Y%m%d')}.{ext}"
                return self._send(200, body.encode("utf-8"), ctype, {"Content-Disposition": f'attachment; filename="{name}"',
                                                                     "Cache-Control": "no-store"})
            if path == "/launches.ics":
                name = f"panel-radar-launches-{datetime.now(TZ).strftime('%Y%m%d')}.ics"
                return self._send(200, launch_ics(snap).encode("utf-8"), "text/calendar; charset=utf-8",
                                  {"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"})
            if path == "/feed.xml":
                return self._send(200, issues_feed(snap).encode("utf-8"), "application/atom+xml; charset=utf-8",
                                  {"Cache-Control": "no-store"})
            if path == "/howto":
                return self._send(200, app.render("howto.html", glossary=GLOSSARY, abbrev=ABBREV))
            if path == "/search":
                return self._send(200, app.render("search.html", q=q.get("q", ""),
                                                  data=_json_script(snap.rows), reswords=_json_script(RES_WORDS)))
            if path == "/model":
                rec = snap.records.get(q.get("k", ""))
                if not rec:
                    # 舊連結（歷期週報、已看紀錄）的機型後來被更正或合併，key 變了：同品牌同機型只剩一款就直接帶過去
                    alt = resolve_key(snap, q.get("k", ""))
                    if len(alt) == 1:
                        return self._redirect("/model?k=" + quote(alt[0], safe=""))
                    if alt:
                        return self._redirect("/search?q=" + quote(" ".join(
                            x for x in [snap.records[alt[0]].spec.brand, snap.records[alt[0]].spec.model] if x)))
                    return self._send(404, app.render("msg.html", title="找不到", msg="找不到這個機型，可能已被排除。"))
                app.state.mark_seen({"rec:" + rec.key: None})
                watching = rec.key in app.state.watches()
                if watching:
                    app.state.ack_watch({rec.key: watch_snapshot(rec)})  # 打開機型頁＝看過它的變動
                same = [model_row(r) for r in snap.records.values() if r.key != rec.key and r.confidence != Confidence.E
                        and (r.spec.brand or "").lower() == (rec.spec.brand or "").lower()
                        and (r.spec.model or "").lower() == (rec.spec.model or "").lower()]
                pend = [p for p in app.state.pending() if p.get("key") == rec.key]
                vflags = visible_flags(rec)
                mrow, wnow = model_row(rec), app.state.watches()
                watch_targets = [{"type": t, "label": WATCH_TYPES[t], "val": mrow[f], "on": target_key(t, mrow[f]) in wnow}
                                 for t, f in TARGET_FIELD.items() if mrow.get(f)]
                all_notes = app.state.notes()
                return self._send(200, app.render("model.html", rec=rec, row=model_row(rec), fields=field_rows(rec), flags=vflags,
                                                  note_targets=model_note_targets(all_notes, rec, mrow),
                                                  art_bm={e["val"] for e in all_notes.values() if e["type"] == "art" and e["bm"]},
                                                  conf=confidence_reasons(rec, vflags), fix=fix_target(q.get("fix")),
                                                  timeline=field_timeline(snap.events.get(rec.key, [])), tw_w=TIMELINE_W, tw_h=TIMELINE_H,
                                                  events=list(reversed(snap.events.get(rec.key, []))), same=same,
                                                  edit=edit_values(rec), edit_fields=EDIT_FIELDS, pending=pend,
                                                  can_push=bool(app.settings.github_token) and not self._external(),
                                                  today=datetime.now(TZ).strftime("%Y-%m-%d"),
                                                  card=report.panel_card(rec), watching=watching, watch_targets=watch_targets,
                                                  peers=price_peers(snap, rec.key), peer_pct=PEER_PCT,
                                                  similar=similar_models(snap, rec.key), life=lifecycle(rec),
                                                  terms=model_terms(rec), opts=panel_options(snap, rec),
                                                  series=series_compare(snap, rec)))
            if path == "/issues":
                pa, pb = q.get("a", ""), q.get("b", "")
                pair = issue_pair(snap, pa, pb) if pa and pb else None
                return self._send(200, app.render("issues.html", issues=snap.issues, q=q.get("q", ""), pair=pair, pa=pa, pb=pb,
                                                  ic=chart_issue_counts(snap.issues), ch_w=CH_W, ch_h=CH_H, ch_pad=CH_PAD,
                                                  icm=chart_issue_counts(snap.issues, w=CHM_W, h=CHM_H, pad=CHM_PAD, labels=2),
                                                  chm_w=CHM_W, chm_h=CHM_H, chm_pad=CHM_PAD,
                                                  seen=app.state.seen()["items"], data=_json_script(snap.issue_search)))
            m = re.fullmatch(r"/issue/(\d{4}-\d{2}-\d{2})", path)
            if m:
                d = m.group(1)
                iss = snap.issue_by_date.get(d)
                if not iss and d in (getattr(snap, "issue_alias", None) or {}):  # DI-082：舊網址轉到現在的期別
                    return self._send(301, b"", extra={"Location": "/issue/" + snap.issue_alias[d]})
                if not iss:
                    return self._send(404, app.render("msg.html", title="找不到", msg="沒有這一期。"))
                dates = [i["date"] for i in snap.issues]
                i = dates.index(d)
                keys = {"issue:" + d: None}
                if iss.get("mail_date"):
                    keys["issue:" + iss["mail_date"]] = None
                for cards in iss["sections"].values():
                    keys.update({"rec:" + c["key"]: None for c in cards if c.get("key")})
                app.state.mark_seen(keys)
                return self._send(200, app.render("issue.html", d=d, issue=iss, sections=archive.SECTIONS,
                                                  prev=dates[i + 1] if i + 1 < len(dates) else "",
                                                  next=dates[i - 1] if i > 0 else ""))
            if path == "/analysis":
                return self._send(200, app.render("analysis.html", an=snap.analysis, sc=chart_scatter(snap.rows),
                                                  cu=analysis_custom(snap, q),
                                                  mkc=maker_links(chart_makers(snap.rows)), ch_w=CH_W, ch_h=CH_H, ch_pad=CH_PAD,
                                                  scm=chart_scatter(snap.rows, CHM_W, CHM_H, CHM_PAD, sparse=True),
                                                  mkcm=maker_links(chart_makers(snap.rows, w=CHM_W, mobile=True)),
                                                  w7=analysis_charts(snap.rows),
                                                  chm_w=CHM_W, chm_h=CHM_H, chm_pad=CHM_PAD))
            if path == "/analysis/cross":
                t = next((t for t in snap.analysis.get("cross_tables") or [] if t["title"] == q.get("t")), None)
                if not t:
                    return self._send(404, app.render("msg.html", title="找不到", msg="沒有這一組交叉分析。"))
                return self._send(200, app.render("cross.html", t=t))
            if path == "/unseen":
                return self._send(200, app.render("unseen.html", un=unseen_for(app.state, snap), muted=app.state.muted_brands(),
                                                  baseline=tw(app.state.seen().get("baseline"), "%Y-%m-%d")))
            if path == "/corrections":
                pv = None
                pk, pf, pval = q.get("pk", "").strip()[:200], q.get("pf", ""), q.get("pv", "")
                pk_cands = []
                if pk and pk not in snap.records:  # DI-110：不用抄 key，打機型名稱也行；同名有多款就列出來選
                    pk_cands = find_models_by_name(snap, pk)
                    if len(pk_cands) == 1:
                        pk = pk_cands[0]["key"]
                        pk_cands = []
                if pk and not pk_cands:
                    rec = snap.records.get(pk)
                    if not rec:
                        pv = {"error": "找不到這個機型（可以打品牌和機型名稱，例如 ASUS Zenbook 14）", "key": pk}
                    else:
                        text, errs = preview_csv(rec, pf, pval)
                        pv = ({"error": "；".join(errs), "key": pk} if errs else correction_impact(snap, rec, text))
                        curmap = edit_values(rec)
                        pv.update(key=pk, label=f"{rec.spec.brand} {rec.spec.model}", f=pf, v=pval,
                                  cur=curmap.get(pf, ""), cur_txt=(curmap.get(pf, "") or "（空白）"), curmap=curmap)
                # I48：批次更正（GET 只篩候選、產生預覽，不寫入；確認要 POST /corrections/batch）
                bf = q.get("bf", "") if q.get("bf", "") in EDIT_LABEL else ""
                bq_brand, bq_kw = q.get("bb", "")[:80], q.get("bq", "")[:80]
                bsel = [k for k in parse_qs(u.query).get("bk", [])][:BATCH_MAX + 1]
                batch = {"f": bf, "brand": bq_brand, "kw": bq_kw, "v": q.get("bv", "")[:200], "sel": set(bsel),
                         "note": q.get("bn", "") or f"批次網頁更正 {datetime.now(TZ).strftime('%Y-%m-%d')}",
                         "url": q.get("bu", "")[:SOURCE_URL_MAX], "brands": batch_brands(snap),
                         "cands": batch_candidates(snap, bq_brand, bq_kw, bf), "pv": None}
                if q.get("bstep") == "preview":
                    batch["pv"] = batch_preview(snap, bsel, bf, batch["v"], batch["note"])
                pending = list(reversed(app.state.pending()))
                cmeta = app.state.correction_meta()
                pf_sel = (pv.get("f") if pv and pv.get("f") in EDIT_LABEL else "") or (pf if pf in EDIT_LABEL else "") or EDIT_FIELDS[0][1]
                bf_sel = bf or EDIT_FIELDS[0][1]
                return self._send(200, app.render("corrections.html", pending=pending,
                                                  overlay=snap.overlay, can_push=bool(app.settings.github_token) and not self._external(),
                                                  hints=correction_hints(snap), pv=pv, edit_fields=EDIT_FIELDS,
                                                  pk_q=q.get("pk", "")[:200] if pk_cands else "", pk_cands=pk_cands, pf_q=pf, pv_q=pval,
                                                  cmeta=cmeta, batch=batch,
                                                  rs=q.get("rs", ""), bt=q.get("bt", ""), bcount=q.get("bc", ""),
                                                  model_opts=correction_model_options(snap),
                                                  value_opts=correction_value_options(snap),
                                                  note_opts=correction_note_options(pending, snap.records.values()),
                                                  url_opts=correction_url_options(cmeta),
                                                  kw_opts=correction_keyword_options(snap),
                                                  field_ph=FIELD_PLACEHOLDERS, pf_sel=pf_sel, bf_sel=bf_sel,
                                                  pv_cur_json=_json_script(pv.get("curmap") or {}) if pv and pv.get("curmap") else ""))
            m = re.fullmatch(r"/corrections/([\w.-]+\.csv)", path)
            if m:
                p = next((p for p in app.state.pending() if p.get("csv") == m.group(1)), None)
                if not p:
                    return self._send(404, b"not found", "text/plain")
                return self._send(200, ("\ufeff" + p["csv_text"]).encode("utf-8"), "text/csv; charset=utf-8",
                                  {"Content-Disposition": f'attachment; filename="{p["csv"]}"'})
            if path == "/panel":
                # 152／I58：面板料號頁（用在哪些機型、依時間排）；沒帶料號就只顯示查詢框
                pq = (q.get("p", "") or "").strip()[:80]
                return self._send(200, app.render("panel.html", pu=panel_usage(snap, pq)))
            if path == "/compare.xlsx":
                # I29：目前比較的機型匯出 Excel（保留最好數值綠底、不同列標示）；少於 2 款不產生檔案
                keys = [k for k in parse_qs(urlsplit(self.path).query).get("k", []) if k][:COMPARE_MAX]
                cmp = compare_table(snap, keys)
                if len(cmp["recs"]) < 2:
                    return self._send(400, app.render("msg.html", title="無法匯出",
                                                      msg="選的機型少於 2 款，沒有可以對照的內容；請先在比較頁選 2～4 款再匯出 Excel。"))
                from . import xlsx_views
                name = f"compare-{datetime.now(TZ).strftime('%Y%m%d')}.xlsx"
                return self._send(200, xlsx_views.compare_workbook(cmp),
                                  "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                                  {"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"})
            if path == "/compare":
                keys = [k for k in parse_qs(urlsplit(self.path).query).get("k", []) if k][:COMPARE_MAX]
                return self._send(200, app.render("compare.html", cmp=compare_table(snap, keys), limit=COMPARE_MAX))
            if path == "/timeline":
                return self._send(200, app.render("timeline.html", **timeline_ctx(snap, q)))
            if path == "/rank":
                metric = q.get("f", RANK_METRICS[0][0])
                if metric not in {m[0] for m in RANK_METRICS}:
                    metric = RANK_METRICS[0][0]
                size = q.get("sz", "") if q.get("sz", "") in RANK_SIZES else ""
                tech = q.get("t", "") if q.get("t", "") in ("OLED", "LCD") else ""
                rumor = q.get("d") == "1"
                cs, cr = q.get("cs", "")[:8], q.get("cr", "")[:16]
                return self._send(200, app.render("rank.html", rows=rank_rows(snap, metric, size, tech, rumor), metrics=RANK_METRICS,
                                                  sizes=RANK_SIZES, f=metric, sz=size, t=tech, d=rumor, top=RANK_TOP,
                                                  sr=size_res_table(snap, cs, cr, rumor), sro=size_res_options(snap, rumor),
                                                  cs=cs, cr=cr))
            if path == "/api/notes":
                # Wave 7A：我的筆記與收藏（只給自己看）；?type= 類型、tag= 標籤、flag=bm／report／todo
                return self._json(200, {"ok": True} | notes_view(app.state.notes(), q.get("type", ""), q.get("tag", "")[:NOTE_TAG_LEN],
                                                                  q.get("flag", "")))
            if path == "/api/prefs":
                # DI-113：我的設定。?download=1 下載成檔案（匯出）
                body = {"ok": True, "prefs": app.state.prefs(), "labels": PREF_KEYS, "version": WEB_VERSION}
                if q.get("download"):
                    data = json.dumps(body, ensure_ascii=False, indent=1).encode("utf-8")
                    fn = f"panel-radar-settings-{datetime.now(TZ):%Y%m%d}.json"
                    return self._send(200, data, "application/json; charset=utf-8",
                                      {"Content-Disposition": f'attachment; filename="{fn}"'})
                return self._json(200, body)
            if path == "/api/issue-models":
                return self._json(200, issue_models(snap))
            if path == "/api/palette":
                return self._json(200, palette_items(snap))
            if path == "/settings":  # DI-116（12-29）：設定集中一頁
                muted = app.state.muted_brands()
                return self._send(200, app.render("settings.html", muted=muted,
                                                  mute_brands=sorted({r["b"] for r in snap.rows if r["b"]}, key=str.casefold)))
            if path == "/status":
                return self._send(200, app.render("status.html", external=self._external(), client=self._client(),
                                                  broken_files=broken_state_files()))
            return self._send(404, app.render("msg.html", title="找不到", msg="沒有這一頁。"))

        # POST --------------------------------------------------------------
        def do_POST(self):
            try:
                self._post()
            except ValueError as exc:
                self._json(400, {"ok": False, "error": str(exc)})
            except Exception:
                log.exception("POST 錯誤")
                self._json(500, {"ok": False, "error": "伺服器出錯了"})

        def _post(self):
            path = urlsplit(self.path).path
            if not self._same_origin():
                # 記下判斷用的標頭（不含 cookie、密碼），NAS 上 docker logs 看得到原因
                log.warning("來源檢查擋下 %s：Origin=%r Host=%r X-Forwarded-Host=%r X-Forwarded-Port=%r Sec-Fetch-Site=%r",
                            path, self.headers.get("Origin"), self.headers.get("Host"), self.headers.get("X-Forwarded-Host"),
                            self.headers.get("X-Forwarded-Port"), self.headers.get("Sec-Fetch-Site"))
                if path == "/login":
                    return self._login_page(403, LOGIN_ORIGIN_HELP)
                return self._json(403, {"ok": False, "error": "來源不對"})
            if path == "/login":
                form = {k: v[0] for k, v in parse_qs(self._body(4096).decode("utf-8", "replace")).items()}
                ext = self._external()
                cookie = self.headers.get("Cookie")
                token, err = app.auth.login(form.get("password", ""), self._client(), ext, app.auth.device_ok(cookie))
                if not token:  # DI-101：錯誤訊息直接畫在頁面上，不放進網址
                    return self._login_page(401, err)
                cookies = [app.auth.cookie(token, (EXT_SESSION_DAYS if ext else SESSION_DAYS) * 86400)]
                if not app.auth.device_ok(cookie):
                    cookies.append(app.auth.cookie(app.auth.device_token(), DEVICE_DAYS * 86400, name="di_d"))
                return self._redirect("/", {"Set-Cookie": cookies})
            if path == "/logout":
                self._body(1024)
                app.auth.logout(self.headers.get("Cookie"))
                return self._redirect("/login?e=out", {"Set-Cookie": app.auth.cookie("x", 0)})
            if not self._authed():
                return self._json(401, {"ok": False, "error": "請重新登入"})
            if path == "/logout-all":  # DI-064：懷疑密碼外流時，讓所有裝置（含這台）都要重新登入
                self._body(1024)
                app.auth.logout_all()
                return self._redirect("/login?e=all-out",
                                      {"Set-Cookie": app.auth.cookie("x", 0)})
            if path == "/signals/review":
                # I55：/signals 上的「已證實／已推翻」按鈕（一般表單，不靠 app.js）。來源檢查、登入照其他動作。
                form = {k: v[0] for k, v in parse_qs(self._body(4096).decode("utf-8", "replace")).items()}
                back = form.get("back", "/signals")
                back = back if back.startswith("/signals") and "\n" not in back and "\r" not in back else "/signals"
                sid = form.get("id", "")
                s = next((x for x in (app.snap.market if app.snap else []) if str(x["id"]) == sid and signals.is_rumor(x)), None)
                if s is None:
                    return self._redirect(back + ("&" if "?" in back else "?") + "rv=bad")
                mark = form.get("mark", "")
                app.state.set_rumor_review(s["id"], mark, {"title": s["title"], "src": signals.source_of(s)})
                return self._redirect(back + ("&" if "?" in back else "?") + ("rv=ok" if mark in signals.REVIEW_LABEL else "rv=clear"))
            if path == "/corrections/batch":
                # I48：批次更正「確認套用」（一般表單）。重新驗證全部；有任何一台不行就整批不寫。只存 NAS，不送 GitHub。
                form = parse_qs(self._body(65536).decode("utf-8", "replace"))
                one = lambda k: (form.get(k) or [""])[0]
                snap = app.snap
                if one("act") != "confirm" or not snap:
                    return self._redirect("/corrections?bt=cancel#batch")
                bp = batch_preview(snap, form.get("bk", []), one("bf"), one("bv"), one("bn"))
                if not bp["ok"]:
                    errs = bp["errors"] + [f"{r['label']}：{r['error']}" for r in bp["rows"] if r["error"]]
                    return self._send(400, app.render("msg.html", title="批次更正沒有存",
                                                      msg="沒有寫入任何更正：" + "；".join(errs[:8])))
                names = [store_correction(app.state, snap.records[r["key"]], r["text"], bp["note"], one("bu"))
                         for r in bp["rows"]]
                app.rebuild()
                app.state.push_undo("pending_new", {n: "withdrawn" for n in names}, f"批次更正 {len(names)} 台")
                return self._redirect(f"/corrections?bt=ok&bc={len(names)}#batch")
            if path == "/corrections/restore":
                # I49：更正紀錄「還原」：只在 NAS 的更正改成 restored（紀錄保留），欄位回到更正前的值。已送 GitHub 的不在這裡還原。
                form = {k: v[0] for k, v in parse_qs(self._body(4096).decode("utf-8", "replace")).items()}
                res = "none"
                with app.state.lock:
                    rows = app.state.pending()
                    p = next((p for p in rows if p.get("csv") == form.get("csv", "")), None)
                    if p is not None:
                        st = p.get("status") or "nas"
                        if st == "pushed" and p.get("csv") in ((app.snap.overlay if app.snap else {}).get("in_repo") or []):
                            res = "pushed"  # 已合併進 repo：要在 GitHub 刪 CSV
                        elif st == "pushed":  # DI-065：PR 被關掉沒合併時，NAS 這邊也要能停止套用
                            p.update(status="restored", restored=now_utc().isoformat(), pr_not_merged=True)
                            app.state.save_pending(rows)
                            res = "ok"
                        elif st == "nas":
                            p.update(status="restored", restored=now_utc().isoformat())
                            app.state.save_pending(rows)
                            res = "ok"
                        else:
                            res = "done"
                if res == "ok":
                    app.rebuild()
                return self._redirect(f"/corrections?rs={res}#log")
            if path in ("/watch/target", "/watch/prefs", "/watch/mute"):
                return self._watch_form(path)
            if self.headers.get("X-DI") != "1":
                return self._json(403, {"ok": False, "error": "請從網頁操作"})
            data = json.loads(self._body(2_100_000 if path in ("/api/innovation/import", "/api/submit/import")
                                         else 400_000 if path == "/api/prefs" else 65536) or b"{}")
            if path.startswith("/api/submit/"):
                return self._json(*self._submit_post(path, data if isinstance(data, dict) else {}))
            if path == "/api/seen":
                snap = app.snap
                wacks = {}
                if data.get("all") and snap:
                    un = unseen_for(app.state, snap)
                    items = {"rec:" + r["k"]: None for r in un["new"] + un["updated"]}
                    items.update({"sig:" + g["key"]: g.get("v") for g in un["signals"]})
                    items.update({"issue:" + i["date"]: None for i in un["issues"]})
                    wacks = {w["k"]: w["snap"] for w in un["watch"]}
                else:
                    sig = {g["key"]: g.get("v") for g in (snap.signals if snap else [])}
                    items = {}
                    for k in (data.get("keys") or [])[:500]:
                        k = str(k)
                        if k.startswith("sig:"):
                            items[k] = sig.get(k[4:])
                        elif k.startswith(("rec:", "issue:")):
                            items[k] = None
                        elif k.startswith("watch:") and snap:
                            w = next((w for w in watch_items(snap, app.state.watches(), app.state.watch_prefs()) if w["k"] == k[6:] and not w["missing"]), None)
                            if w:
                                wacks[w["k"]] = w["snap"]
                prev = app.state.mark_seen(items)
                prevw = app.state.ack_watch(wacks) if wacks else {}
                n = len(items) + len(prevw)
                label = f"{n} 項標為已看" if data.get("all") else "標為已看"
                uid = app.state.push_undo("seenw", {"seen": prev, "watch": prevw}, label) if (prev or prevw) else ""
                return self._json(200, {"ok": True, "marked": n, "undo": uid})
            if path == "/api/innovation/save":
                try:
                    c = app.inno.save(data if isinstance(data, dict) else {})
                except ValueError as exc:
                    return self._json(400, {"ok": False, "error": str(exc)})
                return self._json(200, {"ok": True, "id": c["id"]})
            if path == "/api/innovation/archive":
                try:
                    c = app.inno.archive(str(data.get("id", "")), bool(data.get("on")))
                except ValueError as exc:
                    return self._json(404, {"ok": False, "error": str(exc)})
                return self._json(200, {"ok": True, "archived": c["archived"]})
            if path == "/api/innovation/import":
                try:
                    r = app.inno.import_cards(data.get("cards") if isinstance(data, dict) else None)
                except ValueError as exc:
                    return self._json(400, {"ok": False, "error": str(exc)})
                return self._json(200, {"ok": True} | r)
            if path == "/api/watch":
                snap = app.snap
                rec = snap.records.get(str(data.get("key", ""))) if snap else None
                if not rec:
                    return self._json(404, {"ok": False, "error": "找不到這個機型"})
                on = bool(data.get("on"))
                prev = app.state.set_watch(rec.key, watch_snapshot(rec) if on else None)
                uid = app.state.push_undo("watch", prev, "關注" if on else "取消關注")
                return self._json(200, {"ok": True, "on": on, "undo": uid})
            if path == "/api/notes":
                # Wave 7A：op＝save／comment／cdel／flag；只存 NAS 的 notes.json
                e = app.state.note_update(str(data.get("type", "")), str(data.get("val", "")), str(data.get("label", "")),
                                          str(data.get("op", "")), data)
                return self._json(200, {"ok": True, "entry": e, "stats": notes_view(app.state.notes())["stats"]})
            if path == "/api/prefs":
                # DI-113：op＝set（{key, v}，v＝null 刪掉）／import（{prefs: {鍵: 字串或 {"v":…}}}，先留一份可復原）
                op = str(data.get("op", ""))
                if op == "set":
                    k = str(data.get("key", ""))
                    v = data.get("v")
                    cur, _ = app.state.set_prefs({k: v if v is None else str(v)})
                    return self._json(200, {"ok": True, "at": cur[k]["at"]})
                if op == "import":
                    raw = data.get("prefs")
                    if not isinstance(raw, dict):
                        raise ValueError("檔案裡沒有設定")
                    ch = {}
                    for k, v in raw.items():
                        v = v.get("v") if isinstance(v, dict) else v
                        if k in PREF_KEYS and (v is None or isinstance(v, str)):
                            ch[k] = v
                    if not ch:
                        raise ValueError("檔案裡沒有認得的設定")
                    cur, prev = app.state.set_prefs(ch)
                    uid = app.state.push_undo("prefs", prev, f"匯入 {len(ch)} 項設定")
                    return self._json(200, {"ok": True, "prefs": cur, "n": len(ch), "undo": uid})
                raise ValueError("不認得的動作")
            if path == "/api/undo":
                ok, msg = app.state.undo(str(data.get("id", "")))
                if ok:
                    app.rebuild()
                return self._json(200 if ok else 410, {"ok": ok, "message": msg, "error": "" if ok else msg})
            if path == "/api/correct":
                return self._json(*self._correct(data))
            if path == "/api/push":
                return self._json(*self._push(str(data.get("csv", ""))))
            if path == "/api/withdraw":
                with app.state.lock:
                    rows = app.state.pending()
                    prev = {}
                    for p in rows:
                        if p.get("csv") == data.get("csv") and p.get("status") not in ("pushed", "withdrawn", "restored"):
                            prev[p["csv"]] = p.get("status") or "nas"
                            p["status"] = "withdrawn"
                    app.state.save_pending(rows)
                app.rebuild()
                uid = app.state.push_undo("pending", prev, "撤回更正") if prev else ""
                return self._json(200, {"ok": True, "undo": uid})
            if path == "/api/update":
                res = app.sync("立即更新")
                msg = ("已是最新版" if not res.get("changed") else
                       ("有新程式，網頁會在幾秒內重開，請稍後重新整理" if res.get("code_changed") else "資料已更新"))
                # DI-114（12-29）：多回 code_changed、before、remote，按鈕才知道要不要等網頁重開、換到哪一版
                return self._json(200 if not res.get("error") else 502,
                                  {"ok": not res.get("error"), "message": res.get("error") or msg, "commit": res.get("commit"),
                                   "note": res.get("note", ""), "code_changed": bool(res.get("code_changed")),
                                   "before": res.get("before") or res.get("commit") or "", "remote": res.get("remote", "")})
            return self._json(404, {"ok": False, "error": "沒有這個動作"})

        def _watch_form(self, path: str):
            """Wave 5A 的一般表單（不靠 app.js）：來源檢查、登入照其他動作；做完導回 back。"""
            form = {k: v[0] for k, v in parse_qs(self._body(8192).decode("utf-8", "replace"), keep_blank_values=True).items()}
            back, _, frag = _safe_back(form.get("back", "/")).partition("#")
            sep = "&" if "?" in back else "?"
            snap = app.snap

            def go(res: str):  # 結果參數放在 # 前面
                return self._redirect(back + sep + res + ("#" + frag if frag else ""))

            if path == "/watch/mute":
                brand = form.get("brand", "").strip()[:60]
                if not brand or any(c in brand for c in "\r\n"):
                    return go("wm=bad")
                app.state.set_muted(brand, form.get("on", "1") == "1")
                return go(("wm=on" if form.get("on", "1") == "1" else "wm=off"))
            if path == "/watch/target":
                typ, val = form.get("type", ""), form.get("val", "").strip()[:120]
                if typ not in TARGET_FIELD or not val or not snap:
                    return go("wt=bad")
                key, on = target_key(typ, val), form.get("on", "1") == "1"
                if on:
                    snp = target_snapshot(snap, typ, val)
                    if not snp:
                        return go("wt=bad")
                    app.state.set_watch(key, snp)
                    app.state.set_watch_pref("types", key, typ)
                else:
                    app.state.set_watch(key, None)
                    for kind in ("types", "groups", "thr"):
                        app.state.set_watch_pref(kind, key, None)
                return go(("wt=on" if on else "wt=off"))
            # /watch/prefs：分組與門檻
            key = form.get("key", "")
            if key not in app.state.watches():
                return go("wp=bad")
            group = (form.get("group_new", "").strip() or form.get("group", "").strip())[:20]
            if group == WATCH_GROUP_NONE or any(c in group for c in "\r\n<>"):
                group = ""
            thr = {}
            for f in THR_FIELDS:
                v = form.get("thr_" + f, "").strip()
                try:
                    if v and float(v) >= 0 and float(v) == float(v) and float(v) < 1e7:
                        thr[f] = float(v)
                except ValueError:
                    pass
            app.state.set_watch_pref("groups", key, group)
            if any(("thr_" + f) in form for f in THR_FIELDS):
                app.state.set_watch_pref("thr", key, thr)
            return go("wp=ok")

        def _correct(self, data: dict) -> tuple[int, dict]:
            snap = app.snap
            rec = snap.records.get(str(data.get("key", ""))) if snap else None
            if not rec:
                return 404, {"ok": False, "error": "找不到這個機型"}
            text, errors = correction_csv(rec, data.get("values") or {}, bool(data.get("exclude")), str(data.get("note", "")))
            if errors:
                return 400, {"ok": False, "error": "；".join(errors)}
            if data.get("preview"):
                # I50：只試算影響哪些統計，不存 CSV、不寫 pending、不重建快照
                imp = correction_impact(snap, rec, text)
                return 200, {"ok": True, "preview": True, "stats": imp["stats"], "changes": imp["changes"],
                             "exclude": imp["exclude"], "message": "這只是預覽，還沒有送出；不送出就什麼都不會改"}
            vals = data.get("values") if isinstance(data.get("values"), dict) else {}
            raw_url = str(vals.get("source_url", "") or "").strip()
            name = store_correction(app.state, rec, text, str(data.get("note", "")), raw_url)  # I47：網址存側檔
            msg = "已存在 NAS，這個網站馬上套用"
            if raw_url and not correction_source_url(raw_url):
                msg += "；來源網址不是 http:// 或 https:// 開頭，沒有存成連結"
            if data.get("push"):
                code, res = self._push(name)
                msg += "；" + (res.get("message") or res.get("error", ""))
            app.rebuild()
            # 只在 NAS 的更正可以復原（等於撤回）；已送到 GitHub 的不行
            uid = "" if data.get("push") else app.state.push_undo("pending_new", {name: "withdrawn"}, "存這筆更正")
            return 200, {"ok": True, "message": msg, "csv": name, "undo": uid}

        def _push(self, name: str) -> tuple[int, dict]:
            if self._external():
                return 403, {"ok": False, "error": "從外網不能送到 GitHub（權杖只在家裡網路用）；先存在 NAS，回到 Tailscale 再送"}
            with app.state.lock:
                rows = app.state.pending()
                p = next((p for p in rows if p.get("csv") == name), None)
                if not p:
                    return 404, {"ok": False, "error": "找不到這筆更正"}
                if p.get("status") == "pushed":
                    return 200, {"ok": True, "message": "已經送過了"}
                res = push_to_github(app.settings, name, p["csv_text"], p.get("label", ""))
                if res["ok"]:
                    p.update(status="pushed", pushed=now_utc().isoformat(), commit=res.get("commit", ""), error="",
                             branch=res.get("branch", ""), pr=res.get("pr"), pr_url=res.get("pr_url", ""))
                else:
                    p["error"] = res["error"]
                app.state.save_pending(rows)
            if res["ok"]:
                pr = f"PR #{res['pr']}" if res.get("pr") else "Pull Request"
                return 200, {"ok": True, "message": f"已開 {pr}（分支 {res.get('branch', '')}），"
                                                   "Wei Che 在 GitHub 合併後，下次蒐集或週報才生效",
                             "pr_url": res.get("pr_url", "")}
            return 502, {"ok": False, "error": res["error"]}

    return Handler


def _safe_back(v: str, default: str = "/") -> str:
    """表單導回的網址只收站內路徑。"""
    v = str(v or "")
    if not v.startswith("/") or v.startswith("//") or "\\" in v or "\r" in v or "\n" in v or len(v) > 600:
        return default
    return v


def _json_script(obj) -> str:
    return json.dumps(obj, ensure_ascii=False).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


GOOD_AFTER_SECONDS = 60


def mark_boot_ok(state_root: Path, repo: Path | None):
    """entry.sh 的連續失敗次數歸零；給 repo 時把現在的 HEAD 記成確定能跑的版本（refs/keep/good）。"""
    try:
        (state_root / "boot-fails").write_text("0\n", encoding="utf-8")
    except OSError:
        pass
    if repo is not None:
        _git(repo, "update-ref", "refs/keep/good", "HEAD", timeout=20)


def uncount_boot(state_dir: Path):
    p = Path(state_dir) / "boot-fails"
    try:
        n = int(p.read_text(encoding="utf-8").strip() or 0)
        p.write_text(f"{max(0, n - 1)}\n", encoding="utf-8")
    except (OSError, ValueError):
        pass


def _confirm_good_later(app, seconds: float):
    time.sleep(seconds)
    if app.snap is not None and not app.restart_requested:
        mark_boot_ok(app.state.root, app.settings.repo_dir)


def serve(cfg: dict, settings: Settings | None = None) -> int:
    settings = settings or Settings.from_env()
    if not settings.password:
        log.error("沒有設定 WEB_PASSWORD（放在 web-state/.env）；為了只讓你看得到，沒有密碼不啟動")
        uncount_boot(settings.state_dir)  # DI-083：設定錯誤不是程式壞掉，不算進自動退版的失敗次數
        return 2
    app = App(settings, cfg)
    if settings.git_sync:
        app.sync("啟動")
    if app.snap is None:
        app.rebuild()
    threading.Thread(target=app.background, daemon=True).start()
    srv = ThreadingHTTPServer((settings.host, settings.port), make_handler(app))
    srv.daemon_threads = True
    # DI-083：開始服務、而且 60 秒後健康檢查還是好的，才算這版能跑：失敗次數歸零、記成 refs/keep/good（退版目標）
    threading.Thread(target=_confirm_good_later, args=(app, GOOD_AFTER_SECONDS), daemon=True).start()
    log.info("周報網頁版 %s 在 http://%s:%d（commit %s）", WEB_VERSION, settings.host, settings.port, app.snap.commit or "—")
    srv.serve_forever()
    return 0


def update_cli(cfg: dict, settings: Settings | None = None) -> dict:
    """`web-update`：給 NAS 維運頁或手動用。拉最新 main，叫網頁服務重新讀資料或重開。"""
    settings = settings or Settings.from_env()
    state = State(settings.state_dir)
    res = git_sync(settings.repo_dir, state.root)
    res["at"] = now_utc().isoformat()
    res["reason"] = "web-update"
    state.save_sync(res)
    if res.get("changed"):
        (state.root / ".reload").write_text("restart" if res.get("code_changed") else "rebuild", encoding="utf-8")
    return {"ok": not res.get("error"), "version": WEB_VERSION, "commit": res.get("commit"),
            "changed": res.get("changed"), "message": res.get("error") or ("已更新" if res.get("changed") else "已是最新版")}
