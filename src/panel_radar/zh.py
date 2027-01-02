"""新聞標題與摘要的台灣繁體中文顯示。

- 蒐集時 AI 可寫 title_zh；原文 title 一律保留。
- 簡體→繁體用 OpenCC（s2twp，沒有就 s2tw／s2t）。套件沒裝或轉換失敗時原文不動，不讓流程中斷。
- 韓文、英文等非中文標題不用規則翻譯；舊資料由 backfill_title_zh 補寫 title_zh。
"""

from __future__ import annotations

import json
import logging
import re

log = logging.getLogger(__name__)

_HANGUL = re.compile(r"[\uac00-\ud7a3]")
_KANA = re.compile(r"[\u3040-\u30ff\u31f0-\u31ff]")
_CJK = re.compile(r"[\u4e00-\u9fff]")
_LATIN = re.compile(r"[A-Za-z]")
TITLE_ZH_MAX = 200
TITLE_ZH_BATCH = 25

_cc = None
_ready = False
_CONFIGS = ("s2twp", "s2tw", "s2t")


def reset() -> None:
    """測試用：清掉已載入的轉換器。"""
    global _cc, _ready
    _cc = None
    _ready = False


def _converter():
    """載入 OpenCC；失敗回 None。"""
    global _cc, _ready
    if _ready:
        return _cc
    _ready = True
    try:
        from opencc import OpenCC
    except Exception:
        _cc = None
        return None
    for cfg in _CONFIGS:
        try:
            _cc = OpenCC(cfg)
            return _cc
        except Exception:
            continue
    _cc = None
    return None


def to_zh_tw(text) -> str:
    """簡體轉台灣繁體。沒有 OpenCC、或轉換失敗時回傳原文。"""
    s = "" if text is None else str(text)
    if not s:
        return s
    cc = _converter()
    if cc is None:
        return s
    try:
        out = cc.convert(s)
    except Exception:
        return s
    return out if isinstance(out, str) else s


def stored_title_zh(original: str, title_zh: str | None = None) -> str:
    """寫入資料庫用的繁中標題：優先用 AI 的 title_zh，否則只在 OpenCC 真的改了字時才存。"""
    zh = to_zh_tw((title_zh or "").strip())
    if zh:
        return zh
    orig = original or ""
    converted = to_zh_tw(orig)
    return converted if converted and converted != orig else ""


def display_title(original: str, title_zh: str | None = None) -> tuple[str, str]:
    """回傳（畫面主標題, 原文）。原文與主標題相同時第二個是空字串。"""
    orig = original or ""
    zh = (title_zh or "").strip()
    shown = to_zh_tw(zh) if zh else to_zh_tw(orig)
    ref = orig if orig and orig != shown else ""
    return shown, ref


def needs_title_zh(title: str) -> bool:
    """標題含韓文／日文假名，或字母以拉丁文為主（且幾乎沒有漢字）時需要譯成中文。"""
    t = title or ""
    if _HANGUL.search(t) or _KANA.search(t):
        return True
    latin, cjk = len(_LATIN.findall(t)), len(_CJK.findall(t))
    return latin > 0 and latin >= cjk * 2 and cjk <= 2


def _clean_title_zh(text) -> str:
    zh = to_zh_tw(str(text or "").strip())
    return zh[:TITLE_ZH_MAX] if zh else ""


def backfill_title_zh(db, llm, should_stop=None) -> dict:
    """替缺少 title_zh 的舊產業標題補台灣繁中。可重跑；失敗不丟例外。"""
    from .llm import BudgetExceeded

    stats = {"pending": 0, "updated": 0, "calls": 0, "skipped": 0, "missing": 0}
    stop = should_stop or (lambda: False)
    pending = []
    for row in db.conn.execute("SELECT id, payload FROM events WHERE category = 'industry' ORDER BY id"):
        try:
            payload = json.loads(row["payload"])
        except (TypeError, ValueError):
            continue
        if (payload.get("title_zh") or "").strip():
            continue
        title = payload.get("title") or ""
        if needs_title_zh(title):
            pending.append((row["id"], title))
    stats["pending"] = len(pending)
    if not pending or llm is None:
        return stats
    if getattr(llm, "calls", 0) >= getattr(llm, "max_calls", 10**9):
        stats["skipped"] = len(pending)
        log.info("舊標題補譯：AI 額度已用完，%d 則留待下次", len(pending))
        return stats

    system = ("你是新聞標題翻譯。只輸出 JSON。"
              "把每則標題譯成簡潔的台灣繁體中文；公司名、產品名、型號維持原文。")
    for i in range(0, len(pending), TITLE_ZH_BATCH):
        if stop():
            stats["skipped"] += len(pending) - i
            break
        batch = pending[i:i + TITLE_ZH_BATCH]
        lines = "\n".join(f"{eid}. {title}" for eid, title in batch)
        user = ('請回覆 {"items":[{"id":編號,"title_zh":"台灣繁體中文標題"}, ...]}\n' + lines)
        try:
            data = llm.complete_json(system, user)
            stats["calls"] += 1
        except BudgetExceeded:
            stats["skipped"] += len(pending) - i
            log.warning("舊標題補譯：AI 額度用完，其餘留待下次")
            break
        except Exception as exc:
            stats["skipped"] += len(batch)
            log.warning("舊標題補譯失敗（不影響蒐集）：%s", exc)
            continue
        got = {}
        items = data.get("items") if isinstance(data, dict) else None
        if isinstance(items, list):
            for it in items:
                if isinstance(it, dict) and it.get("id") is not None:
                    try:
                        got[int(it["id"])] = it.get("title_zh")
                    except (TypeError, ValueError):
                        continue
        for eid, _title in batch:
            zh = _clean_title_zh(got.get(eid))
            if not zh:
                stats["missing"] += 1
                continue
            if db.set_event_title_zh(eid, zh):
                stats["updated"] += 1
    if stats["missing"]:
        log.info("舊標題補譯：模型沒給 title_zh 的有 %d 則", stats["missing"])
    log.info("舊標題補譯：待補 %d、寫入 %d、呼叫 %d", stats["pending"], stats["updated"], stats["calls"])
    return stats
