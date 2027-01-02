"""Excel 儲存格文字跳脫。

以 =、+、-、@、Tab 或歸位字元開頭的字串，Excel 可能當成公式（網頁版 CSV 匯出也用同一份）。
只處理字串；數字與日期原樣回傳，可見文字只多一個單引號。
"""

FORMULA_LEAD = ("=", "+", "-", "@", "\t", "\r")


def safe_href(url) -> str:
    """DI-100（12-29）：信和 Excel 裡的「出處」連結只收 http、https；file://、\\\\主機\\分享、javascript: 一律不做成連結。"""
    u = str(url or "").strip()
    return u if u.lower().startswith(("https://", "http://")) and "\\" not in u[:12] else ""


def excel_safe(value):
    if isinstance(value, str) and value.startswith(FORMULA_LEAD):
        return "'" + value
    return value
