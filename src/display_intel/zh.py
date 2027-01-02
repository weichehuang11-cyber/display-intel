"""新聞標題與摘要的台灣繁體中文顯示。

- 蒐集時 AI 可寫 title_zh；原文 title 一律保留。
- 簡體→繁體用 OpenCC（s2twp，沒有就 s2tw／s2t）。套件沒裝或轉換失敗時原文不動，不讓流程中斷。
- 韓文、英文等非中文標題不用規則翻譯；舊資料要等下次蒐集才會有 title_zh。
"""

from __future__ import annotations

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
