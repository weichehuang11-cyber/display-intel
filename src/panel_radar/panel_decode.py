"""面板型號解碼與面板廠名稱統一。

筆電面板型號的開頭通常代表面板廠，數字常代表尺寸，例如：
  BOE NE160QDM-NY1 → BOE、16.0 吋
  Samsung Display ATNA60CL01 → Samsung Display、16.0 吋
  AUO B140HAN06 → AUO、14.0 吋
推算結果一律標示「推算」，不會覆蓋文章中明確寫出的數值。
"""

from __future__ import annotations

import re
from typing import Optional

# (正規表示式, 面板廠, 尺寸解析方式)
#   "3d"：三位數字，例如 160 → 16.0
#   "atna"：Samsung 兩位數字，例如 60 → 16.0、56 → 15.6
#   None：不推算尺寸
RULES = [
    (r"^ATNA(\d)(\d)", "Samsung Display", "atna"),
    (r"^NE(\d{3})", "BOE", "3d"),
    (r"^NV(\d{3})", "BOE", "3d"),
    (r"^TV(\d{3})", "BOE", "3d"),
    (r"^B(\d{3})[A-Z]{3}", "AUO", "3d"),
    (r"^N(\d{3})[A-Z]{3}", "Innolux", "3d"),
    (r"^LP(\d{3})", "LG Display", "3d"),
    (r"^LQ(\d{3})", "Sharp", "3d"),
    (r"^MN[A-Z]\d{3}", "CSOT", None),
]

MAKER_ALIASES = {
    "Samsung Display": ["samsung display", "samsung", "sdc", "三星顯示", "三星显示", "三星"],
    "LG Display": ["lg display", "lgd", "lg"],
    "BOE": ["boe", "京東方", "京东方"],
    "AUO": ["auo", "友達", "友达", "au optronics"],
    "Innolux": ["innolux", "群創", "群创"],
    "CSOT": ["csot", "tcl csot", "華星", "华星", "tcl 華星", "tcl华星", "tcl"],
    "Sharp": ["sharp", "夏普"],
    "Tianma": ["tianma", "天馬", "天马"],
    "Visionox": ["visionox", "維信諾", "维信诺"],
    "Everdisplay": ["everdisplay", "edo", "和輝", "和辉"],
    "JDI": ["jdi", "japan display"],
    "InfoVision": ["infovision", "ivo", "龍騰", "龙腾"],
    "HKC": ["hkc", "惠科"],
    "CEC Panda": ["cec panda", "熊貓", "熊猫"],
}

KNOWN_MAKERS = set(MAKER_ALIASES)

# 面板型號中「尺寸數字後面兩個字母」的解析度代碼，例如 LP160WQ1 → WQ、NE160WUM → WU
# 預設只放確認過的代碼；config.yaml 的 panel_res_codes 可增加（也可寫「AUO:UA」只套用某家面板廠）
DEFAULT_RES_CODES = {"WU": (1920, 1200), "WQ": (2560, 1600)}
RES_CODES: dict[str, tuple[int, int]] = dict(DEFAULT_RES_CODES)


def configure_res_codes(cfg: dict):
    RES_CODES.clear()
    RES_CODES.update(DEFAULT_RES_CODES)
    for code, res in (cfg.get("panel_res_codes") or {}).items():
        m = re.fullmatch(r"\s*(\d{3,4})\s*[x×*]\s*(\d{3,4})\s*", str(res))
        if m:
            RES_CODES[str(code).strip().upper()] = (int(m.group(1)), int(m.group(2)))

# 154：可設定的命名片段。只在 EDID 與既有 RULES 都解不出時才套用，既有能解出的料號結果完全不變。
# config.yaml 的 panel_extra_rules 範例：
#   panel_extra_rules:
#     - {pattern: "^TL(\\d{3})", maker: Tianma, size: 3d}
#     - {pattern: "^VX", maker: Visionox}
# size 只認 "3d"（三位數字，例如 160 → 16.0）、"atna"（兩位數字）或不寫（不推算尺寸）；pattern 不是合法正規表示式或沒寫 maker 的略過。
EXTRA_RULES: list[tuple[str, str, Optional[str]]] = []


def configure_extra_rules(cfg: dict):
    EXTRA_RULES.clear()
    for item in (cfg.get("panel_extra_rules") or []):
        if not isinstance(item, dict):
            continue
        pat, maker = str(item.get("pattern") or "").strip(), str(item.get("maker") or "").strip()
        size = item.get("size")
        size = str(size).strip().lower() if size else None
        if not pat or not maker or size not in (None, "3d", "atna"):
            continue
        try:
            rx = re.compile(pat)
        except re.error:
            continue
        if size and rx.groups < (2 if size == "atna" else 1):
            continue  # 要推尺寸卻沒有數字群組
        EXTRA_RULES.append((pat, canonical_maker(maker) or maker, size))


# EDID 面板識別碼（3 個字母廠商代碼＋4 位十六進位），評測網站常以這種格式標示，例如 BOE0AAE、SDC4189
EDID_VENDORS = {"BOE": "BOE", "AUO": "AUO", "SDC": "Samsung Display", "LGD": "LG Display", "CMN": "Innolux",
                "SHP": "Sharp", "CSO": "CSOT", "IVO": "InfoVision", "TMA": "Tianma", "NCP": "Visionox"}


def canonical_maker(name: Optional[str]) -> Optional[str]:
    """把各種寫法統一成標準面板廠名稱，例如「京东方」→「BOE」。認不得就原樣回傳。"""
    if not name:
        return None
    n = name.strip().lower()
    for canon, aliases in MAKER_ALIASES.items():
        if n == canon.lower() or n in aliases:
            return canon
    for canon, aliases in MAKER_ALIASES.items():
        if any(len(a) >= 3 and a in n for a in aliases):
            return canon
    return name.strip()


def decode(panel_model: Optional[str]) -> Optional[dict]:
    """從面板型號推算面板廠與尺寸。認不得回傳 None。"""
    if not panel_model:
        return None
    m_str = re.sub(r"[\s\-]", "", panel_model.upper())
    edid = re.fullmatch(r"([A-Z]{3})([0-9A-F]{4})", m_str)
    if edid and edid.group(1) in EDID_VENDORS:
        return {"maker": EDID_VENDORS[edid.group(1)], "size_inch": None, "res": None}
    for pattern, maker, size_mode in RULES:
        m = re.match(pattern, m_str)
        if not m:
            continue
        size = None
        if size_mode == "3d":
            size = int(m.group(1)) / 10
        elif size_mode == "atna":
            size = 10 + int(m.group(1)) + int(m.group(2)) / 10
        if size is not None and not 10 <= size <= 35:
            size = None
        res = None
        if size_mode == "3d":
            code = m_str[m.end(1):m.end(1) + 2]
            res = RES_CODES.get(f"{maker.upper()}:{code}") or RES_CODES.get(code)
        return {"maker": maker, "size_inch": size, "res": res}
    for pattern, maker, size_mode in EXTRA_RULES:  # 154：既有規則都解不出才看額外規則
        m = re.match(pattern, m_str)
        if not m:
            continue
        size = None
        try:
            if size_mode == "3d":
                size = int(m.group(1)) / 10
            elif size_mode == "atna":
                size = 10 + int(m.group(1)) + int(m.group(2)) / 10
        except (IndexError, TypeError, ValueError):
            size = None
        if size is not None and not 10 <= size <= 35:
            size = None
        return {"maker": maker, "size_inch": size, "res": None, "extra_rule": True}
    return None


# ---------- 從網頁原文找面板型號（不經 AI）----------
_EDID_RE = re.compile(r"\b(" + "|".join(EDID_VENDORS) + r")([0-9A-F]{4})\b")
# 結尾不用 \b：Notebookcheck 會寫「ATNA60CL10_0」，底線是文字字元，\b 會讓整個型號找不到（12/5 稽核）
_PART_RE = re.compile(r"\b((?:ATNA|NE|NV|TV|LP|LQ|MN[A-Z]|B|N)\d{2,3}[A-Z0-9]{2,8}(?:[-._][A-Z0-9]{1,6}){0,2})(?![A-Za-z0-9])")


def find_panel_ids(text: str) -> list[dict]:
    """在原文中找面板型號與 EDID 識別碼。回傳 [{id, maker, size_inch, quote}]，quote 是原文片段（逐字）。"""
    out, seen = [], set()
    for m in list(_EDID_RE.finditer(text)) + list(_PART_RE.finditer(text)):
        pid = m.group(0)
        if pid in seen:
            continue
        if m.re is _EDID_RE and not re.search(r"\d", m.group(2)):
            continue  # 四碼都是字母，多半不是識別碼
        if m.re is _PART_RE and len(pid) < 8:
            continue  # 太短容易誤判（例如處理器、晶片組型號）
        dec = decode(pid)
        if not dec:
            continue
        seen.add(pid)
        start, end = max(0, m.start() - 40), min(len(text), m.end() + 40)
        quote = re.sub(r"\s+", " ", text[start:end]).strip()
        out.append({"id": pid, "maker": dec["maker"], "size_inch": dec["size_inch"], "res": dec.get("res"), "quote": quote})
    return out


# ---------- 面板廠必須有原文依據（12/5 稽核）----------
def maker_supported(maker: Optional[str], quote: Optional[str]) -> bool:
    """原文片段是否真的支持這個面板廠：片段裡寫了面板廠名稱（或別名、EDID 代碼），
    或片段裡的面板型號推算出同一家。12/5 稽核：Notebookcheck 只寫「MNG007DA6-1」，AI 卻填了 BOE（型號推算是 CSOT）。"""
    import unicodedata
    if not maker or not quote:
        return False
    canon = canonical_maker(maker)
    q = unicodedata.normalize("NFKC", quote)
    low = q.lower()
    names = {maker.strip().lower(), (canon or "").lower(), *MAKER_ALIASES.get(canon, [])}
    names |= {code.lower() for code, m in EDID_VENDORS.items() if m == canon}
    for a in filter(None, names):
        if re.search(r"[a-z]", a):
            if re.search(r"(?<![a-z])" + re.escape(a) + r"(?![a-z])", low):
                return True
        elif a in low:
            return True
    return any(p["maker"] == canon for p in find_panel_ids(q))


# 筆電品牌自己的 EDID 名稱（Notebookcheck 會印出「LEN140WQ+」「LEN89BB」），不是面板廠料號
_VENDOR_NAME_RE = re.compile(r"LEN[0-9A-Z+]{3,8}")


def laptop_vendor_panel_name(panel_model: Optional[str]) -> bool:
    if not panel_model:
        return False
    return bool(_VENDOR_NAME_RE.fullmatch(re.sub(r"[\s\-]", "", panel_model.upper())))


# ---------- 面板型號和機型對不上（DI-018，12-23）----------
# 評測網站（規格區常寫面板型號）；enrich.PANEL_HUNT_DOMAINS 用同一份
REVIEW_DOMAINS = ("notebookcheck.net", "notebookcheck.org", "notebookcheck.com", "laptopmedia.com",
                  "ultrabookreview.com", "nanoreview.net")

# 從料號就看得出面板技術的前綴（只放確定的）：Samsung ATNA 是 OLED；BOE NE／NV、AUO B…xAN／xAX／xAT、
# Innolux N…、EDID 代碼 CMN（Innolux）是 LCD
_TECH_RULES = [
    (r"^ATNA\d", "oled"),
    (r"^N[EV]\d{3}", "lcd"),
    (r"^B\d{3}[A-Z]A[NXT]", "lcd"),
    (r"^N\d{3}[A-Z]{3}", "lcd"),
    (r"^CMN[0-9A-F]{4}$", "lcd"),
]


def is_edid_code(panel_model: Optional[str]) -> bool:
    """BOE0DA7、SDC4148 這類 EDID 識別碼：看得出面板廠，但不是面板料號。"""
    m = re.sub(r"[\s\-]", "", (panel_model or "").upper())
    edid = re.fullmatch(r"([A-Z]{3})([0-9A-F]{4})", m)
    return bool(edid and edid.group(1) in EDID_VENDORS and re.search(r"\d", edid.group(2)))


def tech_of_part(panel_model: Optional[str]) -> Optional[str]:
    """料號看得出的面板技術："oled"、"lcd"，看不出回傳 None。"""
    m = re.sub(r"[\s\-]", "", (panel_model or "").upper())
    for pat, tech in _TECH_RULES:
        if re.match(pat, m):
            return tech
    return None


def tech_conflict(panel_model: Optional[str], panel_tech: Optional[str]) -> bool:
    """料號推出的技術（OLED／LCD）和機型寫的面板技術不同。"""
    part = tech_of_part(panel_model)
    if not part or not panel_tech:
        return False
    mine = "oled" if "oled" in panel_tech.lower() else "lcd"
    return part != mine


def _slug(s: str) -> str:
    return re.sub(r"[^0-9a-z]+", "", (s or "").lower())


def identity_tokens(brand: Optional[str], model: Optional[str]) -> list[str]:
    """判斷頁面是不是在講這款用的字：品牌第一個字、機型第一個字（至少 3 個字元）。"""
    out = []
    b = (brand or "").split()
    if b and len(_slug(b[0])) >= 2:
        out.append(_slug(b[0]))
    mtoks = [t for t in re.split(r"[\s/（()）,]+", model or "") if t]
    if mtoks and len(_slug(mtoks[0])) >= 3 and _slug(mtoks[0]) not in out:
        out.append(_slug(mtoks[0]))
    return out


def page_about(brand: Optional[str], model: Optional[str], url: Optional[str], title: Optional[str] = "") -> bool:
    """網址或標題寫到這款的品牌或機型名稱。評測頁的比較表會列別款機型的面板型號（例如 Lenovo V17 頁的
    B173HAN04.3 被配給 HP 17 吋），頁面本身要是在講這款才收。看不出（沒有網址也沒有標題）就當作是。"""
    from urllib.parse import unquote, urlsplit
    toks = identity_tokens(brand, model)
    hay = _slug(unquote(urlsplit(url or "").path) + " " + (title or ""))
    if not toks or not hay:
        return True
    return any(t in hay for t in toks)


def review_domain(url: Optional[str]) -> bool:
    from urllib.parse import urlsplit
    host = urlsplit(url or "").netloc.lower()
    return any(host == d or host.endswith("." + d) for d in REVIEW_DOMAINS)
