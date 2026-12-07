"""Excel 儲存格文字跳脫。

以 =、+、-、@、Tab 或歸位字元開頭的字串，Excel 可能當成公式。
只處理字串；數字與日期原樣回傳，可見文字只多一個單引號。
"""

_FORMULA_LEAD = ("=", "+", "-", "@", "\t", "\r")


def excel_safe(value):
    if isinstance(value, str) and value.startswith(_FORMULA_LEAD):
        return "'" + value
    return value
