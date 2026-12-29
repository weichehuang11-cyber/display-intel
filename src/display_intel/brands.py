"""品牌名稱表與標準品牌（不載入 AI 用的套件，比對、世代判斷都可以用）。原本在 extract.py，DI-091（12-29）搬出來。"""
import re

BRAND_CANON = {b.lower(): b for b in [
    "ASUS", "Acer", "Apple", "Dell", "HP", "Lenovo", "MSI", "Samsung", "Microsoft", "Razer", "LG", "Gigabyte",
    "Huawei", "Xiaomi", "Honor", "Framework", "Alienware", "Thunderobot", "Machenike", "Mechrevo", "Colorful",
    "Medion", "Dynabook", "Fujitsu", "VAIO", "Panasonic", "Google", "Infinix", "Tecno", "Chuwi",
    "XMG", "Casper", "TUXEDO", "GPD"]}


BRAND_ALIASES = {"机械革命": "Mechrevo", "機械革命": "Mechrevo", "lg electronics": "LG", "樂金": "LG",
                 "华硕": "ASUS", "華碩": "ASUS", "華硕": "ASUS", "联想": "Lenovo", "聯想": "Lenovo", "惠普": "HP", "戴尔": "Dell", "戴爾": "Dell",
                 "宏碁": "Acer", "微星": "MSI", "苹果": "Apple", "蘋果": "Apple", "华为": "Huawei", "華為": "Huawei",
                 "小米": "Xiaomi", "荣耀": "Honor", "榮耀": "Honor", "雷神": "Thunderobot", "机械师": "Machenike", "外星人": "Alienware", "日本hp": "HP", "日本HP": "HP"}


# DI-091（12-29）：品牌欄常寫成公司全名（Apple Inc.、Samsung Electronics），或把系列名黏在品牌後面（Acer Swift Air 14）
COMPANY_SUFFIXES = {"inc", "inc.", "corp", "corp.", "corporation", "co.", "co", "ltd", "ltd.", "co., ltd.", "co.,ltd.",
                    "limited", "electronics", "technologies", "technology", "computer", "computers", "group",
                    "international", "holdings", "gmbh", "ag", "s.a.", "plc", "llc", "computer inc."}
_SUFFIX_RE = re.compile(r"^(?:[\s,]*(?:" + "|".join(sorted((re.escape(x) for x in COMPANY_SUFFIXES), key=len, reverse=True))
                        + r"))+[\s,.]*$", re.I)
SUB_BRANDS = {"rog": "ASUS", "alienware": "Dell"}
# DI-091 補修（12-29 UX 攻擊）：這些是整個公司名，不是「品牌＋系列」，品牌欄寫這樣就原樣留著。
# LG Philips（LG.Philips LCD）是 LG Display 的舊名、面板廠，拆成 LG＋「PHILIPS 料號」會讓舊更正對不到。
NO_SPLIT = {"lg philips", "lg.philips", "lg philips lcd", "lg.philips lcd", "lg display"}
COMPANY_ALIASES = {"asustek": "ASUS", "asustek computer": "ASUS", "micro-star": "MSI", "micro-star international": "MSI",
                   "hewlett-packard": "HP", "hewlett packard": "HP"}


def canonical_brand(brand: str | None) -> str:
    """只回標準品牌（比對用）：華碩→ASUS、Apple Inc.→Apple、Acer Swift Air 14→Acer；認不得就原樣（去空白）。"""
    b = (brand or "").strip()
    if not b:
        return ""
    low = b.lower()
    if low in BRAND_ALIASES or b in BRAND_ALIASES:
        return BRAND_ALIASES.get(low, BRAND_ALIASES.get(b, b))
    for alias, canon in BRAND_ALIASES.items():
        if not alias.isascii() and b.startswith(alias):
            return canon
    for alias, canon in COMPANY_ALIASES.items():
        if low == alias or (low.startswith(alias + " ") and _SUFFIX_RE.match(low[len(alias):])):
            return canon
    first = low.split()[0]
    if first in SUB_BRANDS:  # ROG、Alienware 是 ASUS、Dell 的子品牌（normalize_identity 也這樣存）
        return SUB_BRANDS[first]
    if low in BRAND_CANON:
        return BRAND_CANON[low]
    if first in BRAND_CANON:
        return BRAND_CANON[first]
    return b
