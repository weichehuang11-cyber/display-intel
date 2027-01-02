"""衍生規格計算與合理性檢查。

衍生規格一律由程式計算，不從文章抄。合理性檢查用來攔下 AI 讀錯或文章筆誤的數值。
"""

from __future__ import annotations

import math
import re
import unicodedata
from typing import Optional

from .panel_decode import maker_supported
from .schema import PanelSpec

COMMON_RATIOS = {"16:9": 16 / 9, "16:10": 16 / 10, "3:2": 3 / 2, "4:3": 4 / 3, "21:9": 64 / 27, "5:4": 5 / 4}

# 欄位 → (最小值, 最大值)。超出範圍的數值會被移除並標記。
PLAUSIBLE_RANGES = {
    "size_inch": (10, 35),
    "res_w": (1024, 7680),
    "res_h": (600, 4320),
    "sdr_nits": (150, 2000),
    "hdr_peak_nits": (300, 4000),
    "srgb_pct": (40, 200),
    "dci_p3_pct": (30, 150),
    "adobe_rgb_pct": (30, 150),
    "ntsc_pct": (30, 150),
    "reflectance_pct": (0.05, 20),
    "haze_pct": (0, 95),
    "uniformity_pct": (50, 100),
    "panel_thickness_mm": (0.1, 10),
    "vrr_min_hz": (1, 120),
    "panel_power_w": (0.3, 40),
    "color_depth_bit": (6, 12),
    "delta_e": (0, 10),
    "refresh_hz": (30, 540),
    "response_ms": (0.01, 50),
    "mini_led_zones": (16, 10000),
    "pwm_hz": (50, 100000),
    "screen_to_body_pct": (50, 100),
}

# 不需要原文依據的欄位（用於識別或由其他欄位推得）
NO_EVIDENCE_NEEDED = {"evidence", "product_type", "regions"}

# ---------- 價格 ----------
# 概略匯率（換算美元用來分價格帶；config.yaml 的 price.fx_to_usd 可覆蓋）
DEFAULT_FX_TO_USD = {"USD": 1.0, "TWD": 0.031, "CNY": 0.14, "EUR": 1.08, "JPY": 0.0067, "GBP": 1.27, "KRW": 0.00073,
                     "INR": 0.012, "AUD": 0.66, "CAD": 0.73, "HKD": 0.128, "SGD": 0.74}
_CURRENCY_HINTS = [  # (正規表示式, 幣別)；順序重要：NT$、US$、HK$ 要在 $ 之前
    (r"nt\$|ntd|twd|新台幣|新臺幣|台幣|臺幣", "TWD"), (r"hk\$|hkd|港幣|港元", "HKD"), (r"(?<![a-z])s\$|sgd", "SGD"),
    (r"(?<![a-z])a\$|aud", "AUD"), (r"(?<![a-z])c\$|cad", "CAD"), (r"us\$|usd|美元|美金|달러|\bdollars?\b", "USD"),
    (r"rmb|cny|人民币|人民幣|\byuan\b|元", "CNY"), (r"jpy|円|税込", "JPY"), (r"eur|€|欧元|歐元", "EUR"),
    (r"gbp|£|英镑|英鎊", "GBP"), (r"krw|₩|원", "KRW"), (r"inr|₹|rs\.", "INR"), (r"\$", "USD"),
]


def normalize_currency(*texts: Optional[str]) -> Optional[str]:
    """從 AI 填的幣別或價格原文判斷幣別代碼。認不得回傳 None。"""
    for t in texts:
        if not t:
            continue
        code = str(t).strip().upper()
        if code in DEFAULT_FX_TO_USD:
            return code
        low = str(t).lower()
        yen = re.search(r"[¥￥]\s*([\d,]+)", low)
        if yen and not re.search(r"円|jpy|rmb|cny|元", low):
            amount = int(yen.group(1).replace(",", "") or 0)
            return "JPY" if amount >= 50000 else "CNY"  # 日圓筆電價格多為六位數，人民幣多為四到五位數
        for pat, cur in _CURRENCY_HINTS:
            if re.search(pat, low):
                return cur
    return None


def price_usd(price: Optional[float], currency: Optional[str], fx: Optional[dict] = None) -> Optional[float]:
    rate = (fx or DEFAULT_FX_TO_USD).get(currency or "")
    return round(price * rate) if price and rate else None


def ppi(res_w: Optional[int], res_h: Optional[int], size_inch: Optional[float]) -> Optional[float]:
    if not (res_w and res_h and size_inch):
        return None
    return round(math.hypot(res_w, res_h) / size_inch, 1)


def aspect_ratio(res_w: Optional[int], res_h: Optional[int]) -> Optional[str]:
    if not (res_w and res_h):
        return None
    if res_w < res_h:  # DI-096（12-29）：寬高寫顛倒（1600x2560）照橫的算；筆電螢幕都是橫的
        res_w, res_h = res_h, res_w
    r = res_w / res_h
    name, val = min(COMMON_RATIOS.items(), key=lambda kv: abs(kv[1] - r))
    if abs(val - r) < 0.015:
        return name
    g = math.gcd(res_w, res_h)
    return f"{res_w // g}:{res_h // g}"


# 16:9 面板的標準對角線：文章常把 17.3 吋寫成 17 吋、15.6 寫成 15、16.1 寫成 16、13.3 寫成 13
STANDARD_16_9 = {13: 13.3, 15: 15.6, 16: 16.1, 17: 17.3}


def actual_size(size: Optional[float], res_w: Optional[int], res_h: Optional[int],
                decoded: Optional[float] = None) -> Optional[float]:
    """文章寫的是整數吋時，推算實際對角線。回傳 None 表示不需修正。

    1. 面板型號推算的尺寸和文章相差 0.6 吋以內 → 以型號為準（例如 17 吋＋NE173… → 17.3）
    2. 否則只在解析度是 16:9 時，套用 16:9 標準尺寸（16:10 的 17 吋是真的 17.0，例如 LG gram 17）
    """
    if not size:
        return None
    if decoded and decoded != size and abs(decoded - size) <= 0.6:
        return decoded
    if size == int(size) and aspect_ratio(res_w, res_h) == "16:9":
        return STANDARD_16_9.get(int(size))
    return None


def density_class(value: Optional[float]) -> Optional[str]:
    if value is None:
        return None
    if value < 150:
        return "一般"
    if value <= 220:
        return "高"
    return "極高"


def plausibility_issues(spec: PanelSpec) -> list[str]:
    """回傳超出合理範圍的欄位清單（欄位名稱）。"""
    bad = []
    for field, (lo, hi) in PLAUSIBLE_RANGES.items():
        v = getattr(spec, field)
        if v is not None and not (lo <= v <= hi):
            bad.append(field)
    p = ppi(spec.res_w, spec.res_h, spec.size_inch)
    if p is not None and p > 400:
        bad.append("ppi")
    if spec.sdr_nits and spec.hdr_peak_nits and spec.hdr_peak_nits < spec.sdr_nits:
        bad.append("hdr_peak_nits")
    return bad


def _norm(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).lower()
    text = text.replace("’", "'").replace("“", '"').replace("”", '"')
    return re.sub(r"\s+", " ", text).strip()


def quote_in_text(quote: str, text: str) -> bool:
    """原文片段是否真的出現在文章中（忽略大小寫、全半形與空白差異）。"""
    q = _norm(quote)
    if len(q) < 2:
        return False
    return q in _norm(text)


# ---------- 數值必須出現在原文片段 ----------
NUMERIC_FIELDS = [f for f, fi in PanelSpec.model_fields.items()
                  if str(fi.annotation) in ("typing.Optional[float]", "typing.Optional[int]")]
# 不會混淆的標準解析度名稱（「4K」「2.8K」「QHD+」「FHD+」有歧義，不接受）
RES_NAMES = [(r"\bwuxga\b", (1920, 1200)), (r"\bwqxga\b", (2560, 1600)), (r"\bwqhd\b(?!\+)|\bqhd\b(?!\+)|\b1440p\b", (2560, 1440)),
             (r"\buhd\b(?!\+)|\b2160p\b", (3840, 2160)), (r"\bfull[\s-]?hd\b(?!\+)|\bfhd\b(?!\+)|\b1080p\b|全高清(?!\+)", (1920, 1080))]
# 色數與色深的標準換算
COLOR_COUNTS = [(r"16\.7\s*(?:million|m\b)|1670\s*万|1670\s*萬", 8), (r"1\.07\s*(?:billion|b\b)|10\.7\s*亿|10\.7\s*億", 10)]


def quote_numbers(quote: str) -> set[float]:
    """原文片段中的數字（處理千分位 1,920／1.499 與全形字）。"""
    q = unicodedata.normalize("NFKC", quote)
    q = re.sub(r"(?<=\d)[,.](?=\d{3}(?!\d))", "", q)
    # 緊接在英文字母後面的數字是型號的一部分（ProArt P16、ROG G14），不算
    #（「2560x1600」的 x 是乘號，例外）
    return {float(x) for x in re.findall(r"(?:(?<![A-Za-z\d.])|(?<=\d[xX]))\d+(?:\.\d+)?", q)}


def value_supported(field: str, value, quote: str, res: tuple | None = None) -> bool:
    """數值欄位：原文片段裡要真的有這個數字（或不會混淆的標準名稱／換算）。"""
    if value is None or field not in NUMERIC_FIELDS:
        return True
    if float(value) in quote_numbers(quote):
        return True
    low = unicodedata.normalize("NFKC", quote).lower()
    if field in ("res_w", "res_h") and res:
        return any(re.search(p, low) and r == res for p, r in RES_NAMES)
    if field == "color_depth_bit":
        return any(re.search(p, low) and b == int(value) for p, b in COLOR_COUNTS)
    return False


def unsupported_values(spec: PanelSpec, skip: set | frozenset = frozenset()) -> list[str]:
    """有原文片段、但片段裡沒有這個數字的欄位（解析度寬高一起判斷）。"""
    bad = []
    res = (spec.res_w, spec.res_h) if spec.res_w and spec.res_h else None
    # 解析度寬高合併判斷（來源常把「3,840×2,400」拆成兩段引用）
    res_quote = " ".join(str(spec.evidence[k]) for k in ("res_w", "res_h") if spec.evidence.get(k))
    for f in NUMERIC_FIELDS:
        v = getattr(spec, f)
        if v is None or f in skip:
            continue
        quote = res_quote if f in ("res_w", "res_h") else spec.evidence.get(f)
        if quote and not value_supported(f, v, str(quote), res):
            bad.append(f)
    if "res_w" in bad or "res_h" in bad:
        bad = [f for f in bad if f not in ("res_w", "res_h")] + [f for f in ("res_w", "res_h") if getattr(spec, f) is not None]
    return bad


def find_res_quote(text: str, w: int, h: int) -> Optional[str]:
    """在全文找明確寫出的解析度（例如「3,840 x 2,400」「2880×1800」），回傳原文片段。"""
    fmt = lambda n: f"{n:,}".replace(",", r"[,.]?")
    m = re.search(rf"{fmt(w)}\s*(?:[x×*]|by)\s*{fmt(h)}", unicodedata.normalize("NFKC", text), re.I)
    if not m:
        return None
    t = unicodedata.normalize("NFKC", text)
    return re.sub(r"\s+", " ", t[max(0, m.start() - 15):m.end() + 15]).strip()


def enforce_evidence(spec: PanelSpec, text: str) -> tuple[PanelSpec, list[str]]:
    """移除沒有原文依據的欄位，回傳（清理後的規格, 被移除的欄位）。

    這是防止 AI 幻覺的主要機制：每個填入的欄位都必須附上逐字出自文章的片段。
    """
    data = spec.model_dump()
    evidence = {k: v for k, v in spec.evidence.items() if isinstance(v, str) and quote_in_text(v, text)}
    dropped = []
    for field, value in data.items():
        if field in NO_EVIDENCE_NEEDED or value in (None, [], ""):
            continue
        if field in ("brand", "model"):
            # 品牌、機型名稱只要出現在文章中即可
            if quote_in_text(str(value), text) or field in evidence:
                continue
        elif field == "price_currency" and "price" in evidence:
            continue  # 幣別以價格原文為依據
        elif field in evidence:
            continue
        data[field] = None
        dropped.append(field)
    if data.get("panel_maker") and "panel_maker" in evidence and not maker_supported(data["panel_maker"], evidence["panel_maker"]):
        # 面板廠要寫在原文片段裡（或片段中的面板型號推算出同一家），否則是 AI 自己猜的
        data["panel_maker"] = None
        evidence.pop("panel_maker", None)
        dropped.append("panel_maker（原文片段沒有這個面板廠）")
    data["evidence"] = evidence
    spec = PanelSpec(**data)
    # 原文片段裡要真的有這個數字（擋下「4K」被換算成 3840×2160、新聞標題被當成尺寸依據這類情況）
    bad = unsupported_values(spec)
    if bad and spec.res_w and spec.res_h and "res_w" in bad:
        # AI 引用的片段沒有數字，但全文其他地方明確寫了 → 改用那段原文當依據
        q = find_res_quote(text, spec.res_w, spec.res_h)
        if q:
            data = spec.model_dump()
            data["evidence"]["res_w"] = data["evidence"]["res_h"] = q
            spec = PanelSpec(**data)
            bad = unsupported_values(spec)
    if bad:
        data = spec.model_dump()
        for f in bad:
            data[f] = None
            data["evidence"].pop(f, None)
        spec = PanelSpec(**data)
        dropped += [f"{f}（原文片段沒有這個數字）" for f in bad]
    return spec, dropped


# ---------- 不是筆電的產品（平板、外接螢幕）----------
_TABLET_RE = re.compile(r"\btab\b|\btablet\b|\bipad\b|matepad|\bxiaoxin pad\b|平板", re.I)
_MONITOR_RE = re.compile(r"monitor|ultrawide|顯示器|显示器|モニター|螢幕$", re.I)
_AIO_RE = re.compile(r"\baio\b|all[\s-]?in[\s-]?one|一體機|一体机|imac|\bstudio\b", re.I)
# 常見外接螢幕系列名稱：AI 有時把它們標成 AIO（11/27 稽核：Odyssey G80HF、Predator X27U、AW3426DW 被列進 AIO）
_MONITOR_MODEL_RE = re.compile(r"\bodyssey\b|\bpredator x\d|\baw\d{4}|\bultragear\b|\bultrafine\b|\bultrawide\b|\bmonitor\b|\bproart display\b", re.I)
# 面板廠自己的面板產品（例如 BOE「16英寸LTPS 3.1K笔记本产品」）不是筆電機型；
# Samsung、LG、Sharp 也賣筆電，所以不列入
PANEL_MAKER_BRANDS = {"boe", "京东方", "京東方", "csot", "tcl csot", "华星", "華星", "auo", "友達", "友达", "innolux", "群創", "群创",
                      "tianma", "天马", "天馬", "visionox", "维信诺", "維信諾", "everdisplay", "和辉", "和輝", "hkc", "惠科",
                      "lg philips", "lg display", "lgd", "samsung display", "sdc", "japan display", "jdi"}
MONITOR_ONLY_BRANDS = {"innocn", "ktc", "aoc", "benq", "viewsonic", "eizo", "koorui", "titan army", "泰坦军团", "huntkey", "jsaux"}
# 12/19 查核（DI-017）：零件網站與 eBay 分類頁的替換面板、螢幕總成被當成筆電機型。只看網址或標題，用明確的零件字樣，
# 不用單獨的「replacement」（新聞常寫「XPS 14 是 XPS 13 的 replacement」）
_PARTS_RE = re.compile(r"lcd[-_ ]?(?:screen|panel)s?\b|laptop[-_ ]screens?\b|replacement[-_ ](?:parts?|laptop|screens?|lcd|display|panel)|"
                       r"screen[-_ ](?:complete[-_ ])?assembly|display[-_ ]assembly|digitizer|屏幕总成|螢幕總成|面板總成|替換螢幕|替换屏|液晶屏幕?更换", re.I)
_PORTABLE_NAME_RE = re.compile(r"zenscreen|portable[\s-]?monitor|mobile[\s-]?monitor|flipgo|便携显示器|便攜螢幕|攜帶式螢幕", re.I)
_PORTABLE_RE = re.compile(r"portable[\s-]?monitor|screen[\s-]?extender|螢幕擴展|屏幕扩展|/monitors?/|攜帶式螢幕|便携屏|便攜螢幕|モバイルモニター", re.I)


def non_laptop_reason(spec: PanelSpec, context: str = "") -> Optional[str]:
    """平板或外接螢幕回傳原因；筆電、AIO 回傳 None。context 可傳入文章標題。"""
    name = f"{spec.brand or ''} {spec.model or ''}"
    if _AIO_RE.search(name):
        return None
    if (spec.product_type or "").lower() == "aio":
        # 標成 AIO 但名稱是外接螢幕系列（且沒有 AIO／iMac 字樣）→ 外接螢幕
        if _MONITOR_MODEL_RE.search(name) or _MONITOR_RE.search(name):
            return "外接螢幕（被誤標成 AIO）"
        # 12/5 稽核：「monitor deals」文章裡的 AOC 27 吋、Vilva 15.6 吋攜帶螢幕被標成 AIO
        if (spec.brand or "").strip().lower() in MONITOR_ONLY_BRANDS or _PORTABLE_RE.search(context or "") \
                or (_MONITOR_RE.search(context or "") and not _AIO_RE.search(context or "")):
            return "外接螢幕（被誤標成 AIO）"
        return None
    if _TABLET_RE.search(name):
        return "平板電腦"
    if _PARTS_RE.search(context or "") or _PARTS_RE.search(name):
        return "替換面板或螢幕總成（零件頁），不是筆電機型"
    if _PORTABLE_NAME_RE.search(name):
        return "攜帶式螢幕"
    if (spec.brand or "").strip().lower() in PANEL_MAKER_BRANDS:
        return "面板廠的面板產品，不是筆電機型"
    if (spec.brand or "").strip().lower() in MONITOR_ONLY_BRANDS:
        return "外接螢幕品牌"
    if _PORTABLE_RE.search(context or ""):
        return "攜帶式／外接螢幕"
    if _MONITOR_RE.search(name) or (spec.size_inch and spec.size_inch >= 21 and _MONITOR_RE.search(context or "")):
        return "外接螢幕"
    if spec.size_inch and spec.size_inch >= 21:
        return "21 吋以上且不是 AIO，多半是外接螢幕"
    return None


# 促銷文章（網址或標題）：原本只認 /deals/ 與 deal；12/5 稽核發現「walmart-slashes-usd750-off」「big-350-price-cut」
# 「…-discounted」這類網址的折扣價被當成上市價
DEAL_PAGE_RE = re.compile(r"/deals?/|\bdeals?\b|cyber monday|black friday|prime day|特價|特价|促銷|促销|"
                          r"\bslash(?:es|ed|ing)?\b|(?:\$|\busd|\bus\$)\s?\d[\d,]*[\s-]?off\b|\d+%[\s-]?off\b|"
                          r"\bprice[\s-](?:cut|drop)s?\b|\bdiscount", re.I)


def deal_page(url_or_title: Optional[str]) -> bool:
    return bool(DEAL_PAGE_RE.search(url_or_title or ""))


# 12/19 查核 12/6 那期（DI-016）：62 筆「新機」裡約 45 筆不是本週新機。來源是零件頁、整新／二手、零售商品頁、
# 社群貼文、促銷或選購文，或處理器、型號年份、上市時間明顯是舊款。這些來源只能證明「這款機型存在」，不能證明是新發表。
_NOT_NEW_RETAIL = re.compile(
    r"(?:^|\.)(?:amazon\.[a-z.]+|ebay\.[a-z.]+|walmart\.com|bestbuy\.com|newegg\.com|target\.com|aliexpress\.[a-z.]+|"
    r"rakuten\.co\.jp|costco\.com|bhphotovideo\.com|microcenter\.com|pcliquidations\.com|blisscomputers\.net|"
    r"cyglobaltech\.com|xoticpc\.com|woot\.com|backmarket\.[a-z.]+|limalaptops\.pe)$")
# DI-016（12-29 重開）：比價網站、二手分類廣告、B2B 批發網站也只能證明「這款存在、有人在賣」，不能證明是新發表
_NOT_NEW_LISTING = re.compile(
    r"(?:^|\.)(?:geizhals\.(?:de|at|eu)|skinflint\.co\.uk|preisvergleich\.heise\.de|idealo\.[a-z.]+|pricespy\.[a-z.]+|"
    r"prisjakt\.[a-z.]+|pricerunner\.[a-z.]+|kelkoo\.[a-z.]+|billiger\.de|kakaku\.com|"
    r"kleinanzeigen\.de|ebay-kleinanzeigen\.de|craigslist\.org|gumtree\.[a-z.]+|olx\.[a-z.]+|mercari\.com|"
    r"leboncoin\.fr|wallapop\.com|marktplaats\.nl|"
    r"accio\.com|alibaba\.com|1688\.com|made-in-china\.com|globalsources\.com|indiamart\.com|tradeindia\.com)$")
_NOT_NEW_SOCIAL = re.compile(
    r"(?:^|\.)(?:facebook\.com|instagram\.com|tiktok\.com|threads\.(?:net|com)|reddit\.com|youtube\.com|"
    r"twitter\.com|pinterest\.com)$")  # x.com 不列：測試用的假網域，真的 X 連結也很少
_NOT_NEW_PARTS = re.compile(r"replacement|screen assembly|display assembly|\blcd (?:panel|screen)s?\b|digitizer|"
                            r"屏幕总成|液晶屏|螢幕總成|面板總成", re.I)
_NOT_NEW_REFURB = re.compile(r"refurbish|\brenewed\b|pre[\s-]?owned|\bused\b|open[\s-]?box|二手|整新|翻新|中古|福利品", re.I)
_NOT_NEW_GUIDE = re.compile(r"\bbest (?:\w+ ){0,3}laptops?\b|laptops? for every|gift guide|buy(?:ing|er'?s) guide|"
                            r"\b(?:knocks?|takes?) \$?\d[\d,]* off\b|選購|导购|導購|推荐|推薦", re.I)
_OLD_CPU = re.compile(r"\b(?:[2-9]|1[0-3])th[\s-]?gen|\bi[3579][\s-](?:[2-9]\d{3}|1[0-3]\d{3})[a-z]{0,2}\b|"
                      r"酷睿.{0,3}(?:1[0-3]|[2-9])代|\bryzen\s*[3579]\s*(?:pro\s*)?[1-7]\d{3}[a-z]{0,2}\b", re.I)


def _host(url: Optional[str]) -> str:
    from urllib.parse import urlsplit
    h = urlsplit(url or "").netloc.lower()
    return h[4:] if h.startswith("www.") else h


def not_new_reason(spec: PanelSpec, url: Optional[str], title: Optional[str], today) -> Optional[str]:
    """這筆「新機」其實不是本期新發表的原因；看不出問題回傳 None。

    url／title 是建立這筆紀錄的文章；today 是報告日期（datetime 或 date）。
    """
    text = f"{url or ''} {title or ''}"
    host = _host(url)
    if _NOT_NEW_PARTS.search(text):
        return "零件或替換螢幕商品頁"
    if _NOT_NEW_REFURB.search(text):
        return "整新或二手商品"
    if _NOT_NEW_RETAIL.search(host):
        return "零售商品頁，看不出發表時間"
    if _NOT_NEW_LISTING.search(host):
        return "比價、二手或批發網站，看不出發表時間"
    if _NOT_NEW_SOCIAL.search(host):
        return "社群貼文，看不出發表時間"
    if deal_page(url) or deal_page(title) or _NOT_NEW_GUIDE.search(text):
        return "促銷或選購文章"
    if _OLD_CPU.search(spec.cpu_platform or ""):
        return f"舊世代處理器（{spec.cpu_platform}）"
    for y in re.findall(r"(?<!\d)(20[12]\d)(?!\d)", spec.model or ""):
        if int(y) < today.year - 1 or (int(y) == today.year - 1 and today.month >= 6):
            return f"型號年份 {y}"
    m = re.match(r"(20\d\d)(?:-(\d\d))?", spec.launch_period or "")
    if m and (today.year * 12 + today.month) - (int(m[1]) * 12 + int(m[2] or 12)) > 6:
        return f"上市時間 {spec.launch_period}"
    return None


# ---------- 世代（DI-020，12-23）：年份、Gen、處理器世代不同就不是同一款 ----------
_YEAR_RE = re.compile(r"(?<!\d)(20[12]\d)(?!\d)")
_GEN_RE = re.compile(r"\bgen(?:eration)?\.?\s*(\d{1,2})\b|第\s*(\d{1,2})\s*代", re.I)
_LENOVO_CODE_RE = re.compile(r"\b1[3-8][A-Z]{2,4}?(\d{1,2})\b")  # 14IRL8、16IAX10、15ARP9：尾數是 Lenovo 的世代
_HP_GEN_RE = re.compile(r"\bG(\d{1,2})[ia]?\b")  # HP EliteBook 840 G11、ZBook G1i（只用在 HP）
# DI-060（12-28）：括號裡常寫的世代，處理器欄空白時也要看得出來
_ORD_GEN_RE = re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)\s*(?:gen(?:eration)?|edition)\b", re.I)  # 11th Edition、12th Gen
_APPLE_CHIP_RE = re.compile(r"(?<![a-z0-9])m([1-9])(?:\s*(?:pro|max|ultra))?(?![a-z0-9])", re.I)  # MacBook Air 13 (M4)
_DELL_NUM_RE = re.compile(r"(?<!\d)(\d{4,5})(?!\d)")  # XPS 13 (9340)、Latitude 7450、Dell 14 Plus (DB14250)（年份 20xx 不算）
_RES_TXT_RE = re.compile(r"\d{3,4}\s*[x×*]\s*\d{3,4}", re.I)  # 型號裡的解析度不算型號數字


def cpu_generation(cpu: Optional[str]) -> Optional[str]:
    """處理器世代代號；寫了好幾顆而且世代不同（例如 Intel 或 AMD 版）就回傳 None。"""
    parts = [p for p in re.split(r"\s*(?:/|,|，|、|\||\bor\b|或)\s*", cpu or "") if p.strip()]
    gens = {_cpu_gen_one(p) for p in parts} - {None}
    return gens.pop() if len(gens) == 1 else None


def _cpu_gen_one(cpu: Optional[str]) -> Optional[str]:
    """處理器世代代號：Intel Core Ultra 7 258V → intel-u2；i7-13700H → intel-13；i7-1165G7 → intel-11；
    Ryzen AI 9 HX 370 → amd-ai3；Ryzen 7 7840HS → amd-7；Apple M4 Pro → apple-m4；Snapdragon X Elite → qc-x1。
    看不出回傳 None（不猜）。"""
    c = (cpu or "").lower()
    if not c:
        return None
    m = re.search(r"core\s*ultra\s*x?[3579]\s*(?:processor\s*)?(\d)\d{2}[a-z]{0,2}\b", c)
    if m:
        return f"intel-u{m.group(1)}"
    m = re.search(r"\bcore\s*[3579]\s+(\d)\d{2}[a-z]{1,2}\b", c)
    if m:
        return f"intel-c{m.group(1)}"
    m = re.search(r"\bi[3579][\s-]*(\d{4,5})[a-z]", c)
    if m:
        d = m.group(1)
        if len(d) == 5:
            return f"intel-{d[:2]}"
        if d[0] == "1" and d[1] in "012345":
            return f"intel-1{d[1]}"
        return f"intel-{d[0]}"
    m = re.search(r"(\d{1,2})th[\s-]?gen", c)
    if m:
        return f"intel-{m.group(1)}"
    m = re.search(r"ryzen\s*ai\s*(?:max\+?\s*)?(?:[3579]\s*)?(?:(?:hx|pro)\s*)*(\d)\d{2}\b", c)
    if m:
        return f"amd-ai{m.group(1)}"
    m = re.search(r"ryzen\s*[3579]\s*(?:pro\s*)?(\d)\d{3}[a-z]{0,3}\b", c)
    if m:
        return f"amd-{m.group(1)}"
    m = re.search(r"\b(?:apple\s*)?m([1-9])(?:\s*(?:pro|max|ultra))?\b", c)
    if m and ("apple" in c or re.fullmatch(r"\s*m[1-9](\s*(pro|max|ultra))?\s*(chip)?\s*", c)):
        return f"apple-m{m.group(1)}"
    if re.search(r"snapdragon\s*x2|\bx2\s*(elite|plus)", c):
        return "qc-x2"
    if re.search(r"snapdragon\s*x\b|\bx\s*(elite|plus)\b|x1e-|x1p-", c):
        return "qc-x1"
    return None


def generation_marks(spec) -> dict:
    """機型的世代記號（只放看得出的）：year（型號年份）、gen（Gen 數字、Nth Gen／Edition、Lenovo 料號尾數、HP G 數字）、
    cpu（處理器世代；Apple 處理器欄空白時看機型名稱的 M 晶片）、num（Dell 四位數型號）、launch（上市年份）。"""
    model = spec.model or ""
    out = {}
    years = set(_YEAR_RE.findall(model))
    if len(years) == 1:
        out["year"] = years.pop()
    from .brands import canonical_brand
    brand = canonical_brand(spec.brand).lower()  # DI-091：Apple Inc.、蘋果也看得出 M 晶片
    m = _GEN_RE.search(model) or _ORD_GEN_RE.search(model)
    if m:
        out["gen"] = int(next(g for g in m.groups() if g))
    else:
        m = _LENOVO_CODE_RE.search(model)
        if m and (spec.brand or "").lower().startswith("lenovo"):
            out["gen"] = int(m.group(1))
        elif (spec.brand or "").strip().upper() == "HP":
            m = _HP_GEN_RE.search(model)
            if m:
                out["gen"] = int(m.group(1))
    cg = cpu_generation(spec.cpu_platform)
    if not cg and brand == "apple":  # 處理器欄空白時看機型名稱裡的 M 晶片（DI-060）
        chips = {f"apple-m{c}" for c in _APPLE_CHIP_RE.findall(model)}
        cg = chips.pop() if len(chips) == 1 else None
    if cg:
        out["cpu"] = cg
    if brand in ("dell", "alienware"):  # Dell 四位數型號 9340／9350 是不同代（DI-060）
        nums = {n for n in _DELL_NUM_RE.findall(_RES_TXT_RE.sub(" ", model)) if not re.fullmatch(r"20[12]\d", n)}
        if len(nums) == 1:
            out["num"] = nums.pop()
    m = re.match(r"\s*(20\d\d)", spec.launch_period or "")
    if m:
        out["launch"] = int(m.group(1))
    return out


def different_generation(a, b) -> Optional[str]:
    """兩筆是不是不同世代：年份、Gen、處理器世代有一項兩邊都有而且不同，或上市年份差 2 年以上。回傳原因或 None。"""
    ga, gb = generation_marks(a), generation_marks(b)
    for k, label in (("year", "型號年份"), ("gen", "世代"), ("cpu", "處理器世代"), ("num", "型號數字")):
        if k in ga and k in gb and ga[k] != gb[k]:
            return f"{label}不同（{ga[k]}／{gb[k]}）"
    if "launch" in ga and "launch" in gb and abs(ga["launch"] - gb["launch"]) >= 2:
        return f"上市年份差 {abs(ga['launch'] - gb['launch'])} 年"
    return None


# ---------- 面板廠產線事件（DI-022，12-23）----------
# 已確認的產線代號 → 城市（12-19 查核：CSOT t12 在武漢、t8 在廣州；只放確認過的）
FAB_LINES = [
    (r"(?<![a-z0-9])t(?:8)(?![0-9])", ("csot", "tcl", "華星", "华星", "china star"), "廣州", "t8"),
    (r"(?<![a-z0-9])t(?:9)(?![0-9])", ("csot", "tcl", "華星", "华星", "china star"), "廣州", "t9"),
    (r"(?<![a-z0-9])t(?:12)(?![0-9])", ("csot", "tcl", "華星", "华星", "china star"), "武漢", "t12"),
    (r"(?<![a-z0-9])b16(?![0-9])", ("boe", "京東方", "京东方"), "成都", "B16"),
]
FAB_CITIES = {"廣州": ("廣州", "广州", "guangzhou", "광저우"), "武漢": ("武漢", "武汉", "wuhan", "우한"),
              "成都": ("成都", "chengdu", "청두")}
_MASS_RE = re.compile(r"mass|volume production|量產|量产|양산|量産|批量|規模化|规模化", re.I)
_RISK_RE = re.compile(r"風險|风险|risk production|試產|试产|trial|pilot|initial production|小批量|樣品|样品|點亮|点亮|"
                      r"驗證|验证|qualif|認證前|认证前|시생산", re.I)
_PROD_RE = re.compile(r"produc|生產|生产|投產|投产|online|出貨|出货|ship|供貨|供货|交付|deliver|생산|양산", re.I)
_FUTURE_RE = re.compile(r"計劃|计划|計畫|預計|预计|將|将|目標|目标|target|scheduled|set for|expected|\bplan|\bwill\b|"
                        r"明年|下半年|年底|年內|年内|예정|내년", re.I)


def _fab_capacity_candidates(quote: str) -> list[float]:
    """產能原文片段裡可能的數字：2.25萬／2.25万 → 22500、2만2500 → 22500、22,500、9k → 9000。"""
    out, used = [], []
    for m in re.finditer(r"(\d+(?:\.\d+)?)\s*만\s*(\d+)?", quote):
        out.append(float(m.group(1)) * 10000 + float(m.group(2) or 0))
        used.append(m.span())
    for m in re.finditer(r"(\d+(?:\.\d+)?)\s*[萬万]", quote):
        out.append(float(m.group(1)) * 10000)
        used.append(m.span())
    for m in re.finditer(r"(\d+(?:\.\d+)?)\s*[kK](?![a-zA-Z])", quote):
        out.append(float(m.group(1)) * 1000)
        used.append(m.span())
    for m in re.finditer(r"\d[\d,]*(?:\.\d+)?", quote):
        if any(a <= m.start() < b for a, b in used):
            continue
        try:
            out.append(float(m.group(0).replace(",", "")))
        except ValueError:
            pass
    return out


def _target_before(text: str, when) -> bool:
    """文字寫的目標時間（年、季）是否早於事件時間 when（已經過了，就不是「未來的計畫」）。看不出回傳 False。"""
    if not when:
        return False
    y = re.search(r"(?<!\d)(20\d\d)(?!\d)", text)
    yy = re.search(r"(?<!\d)(\d\d)\s*q([1-4])|(?<![a-z\d])([1-4])q\s*(\d\d)(?!\d)", text, re.I)
    year = int(y.group(1)) if y else (2000 + int(yy.group(1) or yy.group(4)) if yy else None)
    if not year:
        return False
    q = re.search(r"\bq([1-4])\b|([1-4])q|第\s*([1-4一二三四])\s*季|([1-4一二三四])\s*季度|([1-4])\s*분기|"
                  r"(first|second|third|fourth) quarter", text, re.I)
    names = {"一": 1, "二": 2, "三": 3, "四": 4, "first": 1, "second": 2, "third": 3, "fourth": 4}
    quarter = 4
    if yy:
        quarter = int(yy.group(2) or yy.group(3))
    elif q:
        g = next(x for x in q.groups() if x)
        quarter = names.get(g.lower(), None) or int(g)
    wy, wq = when.year, (when.month - 1) // 3 + 1
    return (year, quarter) < (wy, wq)


def clean_fab(payload: dict, kind: Optional[str] = None, when=None) -> tuple[dict, Optional[str], list[str]]:
    """產線事件的檢查（DI-022）。回傳（整理後的 payload、狀態、問題說明）。
    - 廠區、產能要有原文片段，沒有就不填
    - 產能數字要對得上片段（2.25萬＝22,500；萬、만換算），對不上就換成片段裡唯一的數字或不填
    - 已確認的產線代號（CSOT t8／t9 廣州、t12 武漢、BOE B16 成都）和廠區城市不同時，依代號更正
    - 「量產」要有量產字眼：片段寫風險生產、試產、點亮 → 試產；寫計畫、預計、目標而且時間還沒到 → 規劃
    when：事件時間（datetime 或 ISO 字串），判斷計畫的時間到了沒。"""
    from datetime import datetime
    p = dict(payload or {})
    ev = dict(p.get("evidence") or {})
    p["evidence"] = ev
    flags: list[str] = []
    status = p.get("status") or kind
    if isinstance(when, str):
        try:
            when = datetime.fromisoformat(when.replace("Z", "+00:00"))
        except ValueError:
            when = None
    orig_site = p.get("fab_site")
    if p.get("fab_site") and not ev.get("fab_site"):
        flags.append(f"廠區沒有原文依據，不填：{p['fab_site']}")
        p["fab_site"] = None
    cap = p.get("capacity_sheets_per_month")
    if cap:
        quote = str(ev.get("capacity_sheets_per_month") or "")
        cands = [c for c in _fab_capacity_candidates(quote) if c >= 100] if quote else []
        if not quote:
            flags.append(f"產能沒有原文依據，不填：{cap}")
            p["capacity_sheets_per_month"] = None
        elif not any(abs(c - cap) < 1 for c in cands):
            if len(set(cands)) == 1:
                p["capacity_sheets_per_month"] = int(cands[0])
                flags.append(f"產能依原文換算更正：{cap} → {int(cands[0])}")
            else:
                p["capacity_sheets_per_month"] = None
                flags.append(f"產能和原文對不上，不填：{cap}")
    text = " ".join(str(x) for x in [p.get("generation"), orig_site, p.get("milestone"), p.get("summary"),
                                     *ev.values()] if x).lower()
    maker = f"{p.get('maker') or ''} {ev.get('maker') or ''}".lower()
    hits = [(city, code) for pat, makers, city, code in FAB_LINES
            if any(m in maker for m in makers) and re.search(pat, text)]
    if len(hits) == 1:
        city, code = hits[0]
        site = (p.get("fab_site") or "").lower()
        if not any(n in site for n in FAB_CITIES[city]):
            other_city = any(n in site for c, names in FAB_CITIES.items() if c != city for n in names)
            new = f"{city} {code}" if other_city or not site else f"{city} {p['fab_site']}"
            if other_city:
                flags.append(f"廠區依產線代號 {code} 更正：{p['fab_site']} → {new}")
            p["fab_site"] = new
    if status == "mass_production":
        sq = str(ev.get("status") or "")
        plan_text = f"{sq} {p.get('milestone') or ''}"
        if _RISK_RE.search(f"{plan_text} {p.get('summary') or ''}"):
            status = "trial"
            flags.append("原文寫的是風險生產、試產或點亮，不算量產")
        elif _FUTURE_RE.search(plan_text) and not _target_before(plan_text, when):
            status = "planned"
            flags.append("原文寫的是量產計畫或目標，還不是量產")
        elif sq and not _MASS_RE.search(sq):
            if _PROD_RE.search(sq):
                status = "trial"
                flags.append("原文只寫開始生產，沒有寫量產")
            else:
                status = "other"
                flags.append("原文片段沒有寫量產，狀態改為一般動態")
    p["status"] = status
    return p, status, flags


_WEIGHT_RE = re.compile(r"(\d[\d,]*(?:\.\d+)?)\s*(?:g|kg|grams?|公克|克|公斤|lbs?|pounds)(?![a-z])", re.I)
_CONVERT_RE = re.compile(r"≈|\bapprox(?:imately)?\b|\broughly\b|\babout\b|\baround\b|equivalent|\bconverts?\b|"
                         r"約合|约合|折合|相當於|相当于|換算|换算", re.I)


def _amounts(text: str) -> list[float]:
    return [float(x.replace(",", "")) for x in re.findall(r"\d[\d,]*(?:\.\d+)?", text or "") if x.replace(",", "")]


def price_quote_problem(price: Optional[float], quote: str) -> Optional[str]:
    """價格原文片段的問題（DI-019）：那個數字其實是重量；或是另一種幣別的換算值（例如「£3,699（約 $4,700）」取了後面）。
    沒問題回傳 None。只看片段本身，不猜。"""
    if not price or not quote:
        return None
    for m in _WEIGHT_RE.finditer(quote):
        if abs(float(m.group(1).replace(",", "")) - price) < 0.5:
            return "那個數字是重量"
    c = _CONVERT_RE.search(quote)
    if c:
        before, after = quote[:c.start()], quote[c.end():]
        # 換算字前後各有一種幣別，而且價格是換算字後面的數字 → 換算值
        if normalize_currency(before) and normalize_currency(after) and normalize_currency(before) != normalize_currency(after) \
                and any(abs(a - price) < 0.5 for a in _amounts(after)) and not any(abs(a - price) < 0.5 for a in _amounts(before)):
            return "是另一種幣別的換算值"
    return None


def clean_price(spec: PanelSpec) -> tuple[PanelSpec, list[str]]:
    """統一幣別；認不得幣別或換算後不合理（低於 US$150 或高於 US$10,000）就移除價格。"""
    if not spec.price:
        if spec.price_currency:  # 沒有價格的幣別沒有意義
            data = spec.model_dump()
            data["price_currency"] = None
            data["evidence"].pop("price_currency", None)
            return PanelSpec(**data), []
        return spec, []
    quote = str(spec.evidence.get("price") or "")
    if re.search(r"\bdeals?\b|\bsale\b|\bsave\b|\boff\b|discount|\bcheaper\b|\breduced\b|down from|\bwas \$|marked down|"
                 r"降到|降至|降价|降價|立减|立減|省下?\d|\bat (?:best buy|amazon|walmart|newegg|costco|target)\b|"
                 r"cyber monday|black friday|prime day|折扣|優惠|特價|特价|促銷|促销|到手價|到手价|券後|券后|直降|限時|限时|セール", quote, re.I):
        data = spec.model_dump()
        data["price"] = data["price_currency"] = None
        data["evidence"].pop("price", None)
        return PanelSpec(**data), [f"促銷價不收（只收上市起價）：{quote[:40]}"]
    why = price_quote_problem(spec.price, quote)
    if why:
        data = spec.model_dump()
        data["price"] = data["price_currency"] = None
        data["evidence"].pop("price", None)
        return PanelSpec(**data), [f"{why}，價格不收：{quote[:40]}"]
    # 原文寫的幣別（例如「USD 2,999.99」）優先於 AI 判斷
    cur = normalize_currency(quote) or normalize_currency(spec.price_currency)
    usd = price_usd(spec.price, cur)
    data = spec.model_dump()
    if usd is None or not 150 <= usd <= 10000:
        data["price"] = data["price_currency"] = None
        data["evidence"].pop("price", None)
        return PanelSpec(**data), [f"價格無法判斷幣別或不合理已移除：{spec.price} {spec.price_currency or ''}".strip()]
    data["price_currency"] = cur
    return PanelSpec(**data), []


_PEAK_WORDS = re.compile(r"peak|\bhdr|峰值|最高亮度|max(?:imum)?\s+brightness|highlight", re.I)
_SDR_WORDS = re.compile(r"\bsdr\b|typ(?:ical)?\b|典型|標準|标准|average|平均|sustained|full[\s-]?screen|全屏|全螢幕", re.I)
_HDR_WORDS = re.compile(r"hdr|peak|峰值|最高|max|highlight|dolby|vesa|true\s*black", re.I)
SDR_PEAK_LIMIT = 600  # 筆電 SDR 很少超過 600 nits；寫 peak 又超過就當成 HDR 峰值


def clean_brightness(spec: PanelSpec, keep: set | frozenset = frozenset()) -> tuple[PanelSpec, list[str], dict]:
    """SDR 與 HDR 峰值混用（DI-021）。回傳（新規格, 問題標記, 欄位搬移 {舊欄位: 新欄位 或 None＝刪除}）。keep 裡的欄位不動。
    - SDR 的原文寫「peak／HDR／峰值」、沒寫 SDR／典型，而且數值 >600 → 不是 SDR：HDR 空著就搬過去，否則刪除
    - HDR 峰值的原文完全沒有 HDR／peak／峰值這類字，數值 ≤600 → 是一般亮度：SDR 空著就搬過去，否則刪除"""
    data = spec.model_dump()
    ev = data["evidence"]
    flags, moves = [], {}
    sdr, hdr = data.get("sdr_nits"), data.get("hdr_peak_nits")
    if sdr and "sdr_nits" not in keep:
        q = str(ev.get("sdr_nits") or "")
        if _PEAK_WORDS.search(q) and not _SDR_WORDS.search(q) and sdr > SDR_PEAK_LIMIT:
            if not hdr and "hdr_peak_nits" not in keep:
                data["hdr_peak_nits"], ev["hdr_peak_nits"] = sdr, ev.get("sdr_nits")
                moves["sdr_nits"] = "hdr_peak_nits"
                flags.append(f"原文寫的是峰值亮度，從 SDR 改到 HDR 峰值：{sdr:g} nits")
            else:
                moves["sdr_nits"] = None
                flags.append(f"原文寫的是峰值亮度，不是 SDR，已移除：SDR {sdr:g} nits")
            data["sdr_nits"] = None
            ev.pop("sdr_nits", None)
            sdr = None
    hdr = data.get("hdr_peak_nits")
    if hdr and "hdr_peak_nits" not in keep and moves.get("sdr_nits") != "hdr_peak_nits":
        q = str(ev.get("hdr_peak_nits") or "")
        if q and not _HDR_WORDS.search(q) and hdr <= SDR_PEAK_LIMIT:
            if not sdr and "sdr_nits" not in keep:
                data["sdr_nits"], ev["sdr_nits"] = hdr, ev.get("hdr_peak_nits")
                moves["hdr_peak_nits"] = "sdr_nits"
                flags.append(f"原文沒寫 HDR 或峰值，從 HDR 峰值改到 SDR：{hdr:g} nits")
            else:
                moves["hdr_peak_nits"] = None
                flags.append(f"原文沒寫 HDR 或峰值，已移除：HDR 峰值 {hdr:g} nits")
            data["hdr_peak_nits"] = None
            ev.pop("hdr_peak_nits", None)
    return (PanelSpec(**data), flags, moves) if moves else (spec, [], {})


def clean_spec(spec: PanelSpec, text: str) -> tuple[PanelSpec, list[str]]:
    """依序執行：原文依據檢查 → 價格幣別 → 合理性檢查。回傳清理後的規格與問題標記。"""
    spec, dropped = enforce_evidence(spec, text)
    flags = [f"無原文依據已移除：{f}" for f in dropped]
    spec, pf = clean_price(spec)
    flags += pf
    spec, bf, _ = clean_brightness(spec)
    flags += bf
    bad = plausibility_issues(spec)
    if bad:
        data = spec.model_dump()
        for f in bad:
            if f in data:
                data[f] = None
        spec = PanelSpec(**data)
        flags += [f"數值不合理已移除：{f}" for f in bad]
    return spec, flags


# ---------- 表面處理代碼 ----------
# 業界常用代碼：AG 霧面／抗眩光、AGLR 抗眩光低反射、AR 抗反射鍍膜、BV 亮面（BrightView／Glossy）
SURFACE_LABELS = {"AG": "霧面抗眩光", "AGLR": "抗眩光低反射", "AR": "抗反射鍍膜", "BV": "亮面"}


def surface_code(surface: Optional[str]) -> Optional[str]:
    """把文章寫的表面處理統一成 AG / AGLR / AR / BV（可組合，例如 BV+AR）。認不得回傳 None。"""
    if not surface:
        return None
    t = _norm(surface)
    codes = []
    low_reflect = bool(re.search(r"\baglr\b|low[\s-]?reflect|低反射", t))
    anti_glare = bool(re.search(r"\bag\b|anti[\s-]?glare|matte|non[\s-]?glare|霧面|雾面|防眩|抗眩|非光沢|ノングレア|アンチグレア", t))
    anti_reflect = bool(re.search(r"\bar\b|anti[\s-]?reflect|抗反射|防反射|減反射|减反射|反射防止|反射低減", t))
    glossy = bool(re.search(r"\bbv\b|bright[\s-]?view|gloss|亮面|鏡面|镜面|光面|光沢|グレア|^glare$", t))
    if low_reflect and (anti_glare or "aglr" in t):
        codes.append("AGLR")
    elif anti_glare:
        codes.append("AG")
    if glossy and not anti_glare:
        codes.insert(0, "BV")
    if anti_reflect and "AGLR" not in codes:
        codes.append("AR")
    if low_reflect and not codes:
        codes.append("AR")  # 只寫「低反射」視為抗反射處理
    return "+".join(codes) or None


