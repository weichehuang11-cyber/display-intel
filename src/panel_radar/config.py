"""讀取 config.yaml 與環境變數。"""

from __future__ import annotations

import os
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]


def load_dotenv(path: Path = ROOT / ".env") -> None:
    """簡易 .env 讀取（本機開發用；GitHub Actions 用 Secrets）。"""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip())


def load_config(path: str | Path | None = None) -> dict:
    cfg = _load_config(path)
    from .panel_decode import configure_res_codes
    configure_res_codes(cfg)
    return cfg


DB_NEW_NAME = "panel-radar.sqlite"
DB_OLD_NAME = "intel.sqlite"
_DB_SIDECARS = ("-wal", "-shm", "-journal")


def resolve_database(path: str | Path) -> Path:
    """決定要用哪一份 SQLite。新檔不在、舊檔還在時，先改名；改不成再沿用舊檔。

    讓 NAS 或本機在還沒手動搬檔之前，啟動後仍讀得到原本的資料。
    """
    p = Path(path)
    if not p.is_absolute():
        p = ROOT / p
    parent = p.parent
    new, old = parent / DB_NEW_NAME, parent / DB_OLD_NAME
    # 設定若仍寫舊檔名，但新檔已經在，改用新檔
    if p.name == DB_OLD_NAME and new.exists():
        return new
    if p.exists():
        return p
    # 設定寫新檔名、新檔還沒有、舊檔還在：改名（含 SQLite 附檔），失敗就繼續用舊檔
    if p.name in (DB_NEW_NAME, DB_OLD_NAME) and old.exists() and not new.exists():
        try:
            old.rename(new)
            for suf in _DB_SIDECARS:
                side = Path(str(old) + suf)
                if side.exists():
                    side.rename(Path(str(new) + suf))
            return new
        except OSError:
            return old
    return p


def _load_config(path: str | Path | None = None) -> dict:
    load_dotenv()
    path = Path(path) if path else ROOT / "config.yaml"
    with open(path, encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    report = cfg.setdefault("report", {})
    report["output_dir"] = str(ROOT / report.get("output_dir", "output"))
    report["database"] = str(resolve_database(report.get("database", f"data/{DB_NEW_NAME}")))
    return cfg


def env(name: str, required: bool = False) -> str:
    value = os.environ.get(name, "").strip()
    if required and not value:
        raise RuntimeError(f"缺少環境變數 {name}，請在 .env 或 GitHub Secrets 設定")
    return value


WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]


def _rotate(items: list, n: int, offset: int) -> list:
    """從清單中輪流取 n 個（每天換一組，一週內所有查詢都會用到）。"""
    if not items or n <= 0:
        return []
    if n >= len(items):
        return list(items)
    start = (offset * n) % len(items)
    return [items[(start + i) % len(items)] for i in range(n)]


def slot_date(cfg: dict, when=None):
    """這次執行屬於哪一個「蒐集日」：台灣時間往前推 12 小時（slot_shift_hours）。

    GitHub 排程常延遲數小時（例如 19:17 的排程拖到隔天 01:00 才跑），這樣延遲的執行仍算原本那天，
    週日延遲到週一凌晨也還是週日的完整蒐集。
    """
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo
    tz = ZoneInfo(cfg.get("schedule", {}).get("timezone", "Asia/Taipei"))
    when = (when or datetime.now(tz)).astimezone(tz)
    # GitHub 排程常延遲 7–11 小時（19:17 的排程拖到隔天清晨 6 點），12 小時才夠涵蓋
    return (when - timedelta(hours=(cfg.get("collection") or {}).get("slot_shift_hours", 12))).date()


def apply_profile(cfg: dict, now=None, profile: str | None = None) -> dict:
    """決定這次執行用平日輕量（light）或週日完整（full）設定，結果放在 cfg["run"]。

    profile 未指定時：collection.full_day 那天用 full，enrich_day 那天只做規格補完，其他天用 light。
    展會月（collection.event_months）會額外加查詢。
    """
    from datetime import datetime
    from zoneinfo import ZoneInfo

    tz = ZoneInfo(cfg.get("schedule", {}).get("timezone", "Asia/Taipei"))
    now = (now or datetime.now(tz)).astimezone(tz)
    col = cfg.get("collection") or {}
    if profile in (None, "", "auto"):
        full_day = WEEKDAYS.index(str(col.get("full_day", "sunday")).lower())
        enrich_day = col.get("enrich_day")
        weekday = slot_date(cfg, now).weekday()  # 延遲到隔天凌晨的排程仍照原本那天的模式
        if weekday == full_day:
            profile = "full"
        elif enrich_day and weekday == WEEKDAYS.index(str(enrich_day).lower()):
            profile = "enrich"
        else:
            profile = "light"
    p = dict(col.get(profile) or {})
    tv = cfg.get("sources", {}).get("tavily") or {}
    day = now.date().toordinal()
    queries = tv.get("queries", [])
    n = p.get("tavily_queries_per_run", tv.get("max_queries_per_run", 20))
    if profile in ("enrich", "backfill"):
        chosen = []  # 只做規格補完或回溯，不搜尋本週新聞
    elif profile == "full":
        chosen = list(queries)[:n]
    else:
        chosen = _rotate(queries, n, day)
    event = now.month in col.get("event_months", [])
    if event and profile not in ("enrich", "backfill"):
        chosen += _rotate(tv.get("event_queries", []), col.get("event_extra_queries_per_run", 0), day)
    weekly = cfg.get("schedule", {}).get("cadence", "daily") == "weekly"
    cfg["run"] = {
        "profile": profile,
        "event_month": event,
        "lookback_hours": p.get("lookback_hours", cfg.get("schedule", {}).get("lookback_hours", 170 if weekly else 26)),
        "news_window": p.get("news_window", "7d" if weekly else "1d"),
        "tavily_time_range": p.get("tavily_time_range", "week" if weekly else "day"),
        "tavily_days": p.get("tavily_days"),
        "tavily_queries": chosen,
        "max_ai_calls": p.get("max_ai_calls", cfg.get("llm", {}).get("max_calls_per_run", 40)),
        "enrich_models": p.get("enrich_models", 0),
        "extract_model": p.get("extract_model"),
        "collect_news": profile not in ("enrich", "backfill"),
    }
    return cfg
