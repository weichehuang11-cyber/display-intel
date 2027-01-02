"""查核層：去重、可信度、合併到資料庫、傳聞追蹤。"""

from __future__ import annotations

import hashlib
import re
from difflib import SequenceMatcher

from . import derive
from .db import DB, utcnow
from .zh import needs_title_zh, stored_title_zh, to_zh_tw
from .panel_decode import canonical_maker, decode, laptop_vendor_panel_name, maker_supported
from .schema import (SOURCE_TYPE_CONFIDENCE, Confidence, Extraction, FieldSource, PanelEvent,
                     PanelRecord, PanelSpec, RawArticle)

SPEC_FIELDS = [f for f in PanelSpec.model_fields if f != "evidence"]


def _norm(s) -> str:
    return re.sub(r"[\s\-_()（）®™]+", "", str(s or "")).lower()


# DI-081：「15"」「15 inch」「15-inch」「15吋」是同一個寫法；「2-in-1」不動
_INCH_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:\"|”|″|''|-?\s*inch(?:es)?\b|吋|英寸|인치)", re.I)


def strip_inch(s) -> str:
    return _INCH_RE.sub(r"\1", str(s or ""))


# DI-060（12-29）：同一個世代的不同寫法——「Gen 13」「13th Gen」「(13th Generation)」都寫成 Gen 13；
# 「Surface Laptop (7th Edition)」寫成 Surface Laptop 7（微軟官方就是這兩種叫法）。「13th Gen Intel」是處理器，不動。
_ORD_GEN_TXT = re.compile(r"[（(]?\s*\b(\d{1,2})(?:st|nd|rd|th)\s*gen(?:eration)?\b(?!\s*(?:intel|core|amd|ryzen))\s*[）)]?", re.I)
_GEN_TXT = re.compile(r"\bgen(?:eration)?\.?\s*(\d{1,2})\b", re.I)
_ORD_ED_TXT = re.compile(r"[（(]?\s*\b(\d{1,2})(?:st|nd|rd|th)\s*edition\b\s*[）)]?", re.I)


def canon_generation(model: str) -> str:
    m = _ORD_GEN_TXT.sub(lambda x: f" Gen {x.group(1)} ", model or "")
    m = _GEN_TXT.sub(lambda x: f"Gen {x.group(1)}", m)
    m = _ORD_ED_TXT.sub(lambda x: f" {x.group(1)} ", m)
    return re.sub(r"\s+", " ", m).strip()


def tech_family(tech: str | None) -> str:
    t = (tech or "").lower()
    if "oled" in t:
        return "oled"
    if t:
        return "lcd"
    return "?"


def model_norm(spec: PanelSpec) -> str:
    """機型名稱正規化：去掉括號內的料號、開頭重複的品牌名、空白與符號。

    例如「ASUS ProArt P16（H7607）」與「ProArt P16」→ 都變成 "proartp16"。
    """
    model = strip_inch(re.sub(r"[（(][^）)]*[）)]", " ", spec.model or ""))
    brand = (spec.brand or "").strip()
    if brand and model.lower().lstrip().startswith(brand.lower()):
        model = model.lstrip()[len(brand):]
    return _norm(model)


# 12/20 那期（DI-027）：同一款螢幕因為料號字尾、括號、韓文名稱寫法不同而分成好幾筆
_KO_WORDS = [("옴니북", "OmniBook"), ("젠북", "Zenbook"), ("비보북", "Vivobook"), ("갤럭시 북", "Galaxy Book"), ("갤럭시북", "Galaxy Book"),
             ("그램", "gram"), ("에어", " Air"), ("프로", " Pro"), ("울트라", " Ultra"), ("플립", " Flip"), ("엘리트북", "EliteBook"),
             ("스펙터", "Spectre"), ("파빌리온", "Pavilion"), ("씽크패드", "ThinkPad"), ("아이디어패드", "IdeaPad"), ("요가", "Yoga"),
             ("레기온", "Legion"), ("로그", "ROG"), ("스위프트", "Swift"), ("아스파이어", "Aspire"), ("프레데터", "Predator")]
# 料號字尾：Acer EXO14-72-N56U／SFA14-61M-A76Y（最後一段是處理器、記憶體配置）、HP 14-mh0276TU
_SKU_TAILS = [re.compile(r"^(.*\b[a-z]{2,4}\d{2}-\d{2}[a-z]?)-[a-z0-9]{3,5}$", re.I),
              re.compile(r"^(.*?\S)\s+\d{2}-[a-z]{2}\d{3,4}[a-z]{0,3}$", re.I)]


def model_core(spec: PanelSpec) -> str:
    """比對用的機型核心：括號裡的字留著（年份、世代 2026、M26、UX5406 有意義）、韓文系列名換成英文、去掉料號字尾。
    只用來判斷兩筆是不是同一款（compatible），紀錄的 key 仍用 model_norm，舊連結不會變。"""
    model = canon_generation(spec.model or "")
    for ko, en in _KO_WORDS:
        model = model.replace(ko, en)
    model = strip_inch(re.sub(r"[（()）]", " ", model)).strip()
    brand = (spec.brand or "").strip()
    if brand and model.lower().startswith(brand.lower()):
        model = model[len(brand):].strip()
    for pat in _SKU_TAILS:
        m = pat.match(model)
        if m:
            model = m.group(1)
            break
    return _norm(model)


def panel_key(spec: PanelSpec) -> str:
    """同品牌＋同機型＋同面板選項 = 同一筆紀錄。"""
    size = f"{spec.size_inch:g}" if spec.size_inch else "?"
    res = f"{spec.res_w}x{spec.res_h}" if spec.res_w and spec.res_h else "?"
    return "|".join([_norm(spec.brand), model_norm(spec), size, tech_family(spec.panel_tech), res])


def _compat(a, b, tol=0.0) -> bool:
    """兩個值相容：其中一個不知道，或兩者相同。"""
    if a in (None, "", "?") or b in (None, "", "?"):
        return True
    return abs(a - b) <= tol if isinstance(a, (int, float)) and isinstance(b, (int, float)) else a == b


def distinct_option(a: PanelSpec, b: PanelSpec) -> bool:
    """兩筆都有寫、但刷新率或觸控不同 → 是不同的螢幕選配（例如 60Hz 非觸控 IPS 與 120Hz 觸控 OLED）。"""
    if a.refresh_hz and b.refresh_hz and abs(a.refresh_hz - b.refresh_hz) > 1:
        return True
    return a.touch is not None and b.touch is not None and a.touch != b.touch


def same_brand(a: PanelSpec, b: PanelSpec) -> bool:
    """品牌比對用標準品牌（DI-091：華碩／ASUS、Apple Inc.／Apple 算同一個）。"""
    from .brands import canonical_brand
    return _norm(canonical_brand(a.brand)) == _norm(canonical_brand(b.brand))


def compatible(a: PanelSpec, b: PanelSpec) -> bool:
    """是否可能是同一款機型的同一種面板（缺少的欄位視為相容）。"""
    if not same_brand(a, b):
        return False
    same = (model_norm(a) and model_norm(a) == model_norm(b)) or (model_core(a) and model_core(a) == model_core(b))
    if not same:
        return False
    if derive.different_generation(a, b):
        return False  # 年份、世代、處理器世代不同是不同款（DI-020：Yoga 7i 14IRL8 蓋掉新款）
    fa, fb = tech_family(a.panel_tech), tech_family(b.panel_tech)
    return (_compat(None if fa == "?" else fa, None if fb == "?" else fb)
            and _compat(a.size_inch, b.size_inch, 0.05)
            and _compat(a.res_w, b.res_w) and _compat(a.res_h, b.res_h))


def _richness(spec: PanelSpec) -> int:
    return sum(1 for f in SPEC_FIELDS if getattr(spec, f) not in (None, [], ""))


def find_existing(db: DB, spec: PanelSpec, url: str | None = None) -> PanelRecord | None:
    """找同一款、同一種螢幕的紀錄。同一篇文章裡刷新率或觸控不同的，是不同的螢幕選配，不合併。"""
    same_article_other_option = lambda r: url and r.source_url == url and distinct_option(r.spec, spec)
    keyed = db.get_panel(panel_key(spec))
    cands = [r for r in ([keyed] if keyed else []) + db.all_panels()
             if (r is keyed and not derive.different_generation(r.spec, spec) or compatible(r.spec, spec))
             and not same_article_other_option(r)]
    if not cands:
        return None
    # 有多個螢幕選配時，優先挑刷新率、觸控都相符的那一個
    fit = [r for r in cands if not distinct_option(r.spec, spec)] or cands
    if keyed in fit:
        return keyed
    return max(fit, key=lambda r: _richness(r.spec))


def confidence_for(article: RawArticle, is_rumor: bool) -> Confidence:
    base = SOURCE_TYPE_CONFIDENCE.get(article.source_type, Confidence.C)
    if is_rumor and base.rank > Confidence.D.rank:
        return Confidence.D
    return base


def dedupe_articles(articles: list[RawArticle], db: DB, threshold: float = 0.85) -> list[RawArticle]:
    """移除已處理過的網址，以及標題幾乎相同的轉載文章（保留可信度較高的來源）。"""
    seen_urls = db.seen_urls()
    rank = {"official": 5, "review": 4, "media": 3, "aggregator": 2, "social": 1}
    candidates = sorted((a for a in articles if a.url not in seen_urls),
                        key=lambda a: (-rank.get(a.source_type, 0), -(len(a.content))))
    kept: list[RawArticle] = []
    titles = [(_norm(t), _title_numbers(t)) for t in db.recent_titles()]
    for a in candidates:
        t, nums = _norm(a.title), _title_numbers(a.title)
        # DI-090（12-29）：標題很像、但裡面的數字型號不同（Vivobook S14／S16、M4／M5、15／17 吋）是不同機型，不是轉載
        if any(SequenceMatcher(None, t, o).ratio() >= threshold and nums == on for o, on in titles):
            continue
        kept.append(a)
        titles.append((t, nums))
    return kept


_TITLE_NUM_RE = re.compile(r"[a-z]*\d+(?:\.\d+)?[a-z]*", re.I)


def _title_numbers(title) -> frozenset:
    """標題裡帶數字的詞（S14、M5、16、2026、Gen10），比對轉載用；大小寫不分、吋的寫法統一。"""
    t = _TITLE_INCH_RE.sub(r"\1", str(title or "")).lower()
    return frozenset(_TITLE_NUM_RE.findall(t))


_TITLE_INCH_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:\"|”|″|-?\s*inch(?:es)?\b|吋|英寸)", re.I)


def _derived(rec: PanelRecord) -> PanelRecord:
    s = rec.spec
    dec = decode(s.panel_model)
    rec.size_corrected = derive.actual_size(s.size_inch, s.res_w, s.res_h, dec["size_inch"] if dec else None)
    rec.res_inferred = (f"{dec['res'][0]}×{dec['res'][1]}" if dec and dec.get("res") and not s.res_w else None)
    rec.ppi = derive.ppi(s.res_w, s.res_h, rec.size_corrected or s.size_inch)
    rec.pixel_count = s.res_w * s.res_h if s.res_w and s.res_h else None
    rec.aspect_ratio = derive.aspect_ratio(s.res_w, s.res_h)
    if s.res_w and s.res_h and s.res_w < s.res_h:  # DI-096：標出來，人工更正時改回橫的寫法
        note = f"解析度寬高寫顛倒（{s.res_w}x{s.res_h}），比例照 {s.res_h}x{s.res_w} 算"
        if note not in rec.flags:
            rec.flags.append(note)
    rec.density_class = derive.density_class(rec.ppi)
    rec.panel_maker_inferred = None
    rec.size_inferred = None
    if dec:
        if not s.panel_maker:
            rec.panel_maker_inferred = dec["maker"]
        elif canonical_maker(s.panel_maker) != dec["maker"]:
            note = f"面板型號推算為 {dec['maker']}，與報導的 {s.panel_maker} 不同"
            if note not in rec.flags:
                rec.flags.append(note)
        if not s.size_inch and dec["size_inch"]:
            rec.size_inferred = dec["size_inch"]
    return rec


def recheck_values(rec: PanelRecord) -> list[str]:
    """舊資料套用「數字必須出現在原文片段」規則：移除片段裡沒有該數字的數值（人工更正與面板原廠規格除外）。"""
    skip = {f for f, fs in rec.field_sources.items() if fs.kind in ("manual", "panel_datasheet")} | set(rec.panel_spec_fields)
    bad = derive.unsupported_values(rec.spec, skip)
    pm = rec.spec.panel_model or ""
    if pm and (pm[0].isdigit() and not decode(pm) or laptop_vendor_panel_name(pm)) and "panel_model" not in skip:
        bad.append("panel_model")  # 筆電料號或筆電品牌 EDID 名稱（LEN140WQ+）誤填成面板型號
    pmk = rec.spec.panel_maker
    if pmk and "panel_maker" not in skip and rec.spec.evidence.get("panel_maker") \
            and not maker_supported(pmk, str(rec.spec.evidence["panel_maker"])):
        bad.append("panel_maker")  # 原文片段沒有寫這家面板廠（12/5 稽核）
    if rec.spec.price_currency and not rec.spec.price and "price_currency" not in skip:
        data = rec.spec.model_dump()
        data["price_currency"] = None
        rec.spec = PanelSpec(**data)  # 沒有價格的幣別直接清掉（不算錯誤）
    if not bad:
        return []
    data = rec.spec.model_dump()
    for f in bad:
        why = {"panel_model": "面板型號看起來是筆電料號或品牌 EDID 名稱",
               "panel_maker": "原文片段沒有這個面板廠"}.get(f, "原文片段沒有這個數字")
        note = f"{why}，已移除：{f}={data[f]}（依據：{str(data['evidence'].get(f) or data['evidence'].get('res_w') or '')[:40]}）"
        data[f] = None
        data["evidence"].pop(f, None)
        rec.field_sources.pop(f, None)
        rec.corroborated.pop(f, None)
        if note not in rec.flags:
            rec.flags.append(note)
    rec.spec = PanelSpec(**data)
    return bad


def recheck_panel_model(rec: PanelRecord) -> bool:
    """舊資料套用面板型號規則（DI-018）：EDID 識別碼不是料號；料號推出的 OLED／LCD 和面板技術矛盾、或料號
    來自在講別款的評測頁 → 型號不採用，跟著它補的面板原廠規格也拿掉。人工更正不動。回傳是否有變更。"""
    from .panel_decode import is_edid_code, page_about, review_domain, tech_conflict
    pm = rec.spec.panel_model
    if not pm:
        return False
    src = rec.source_of("panel_model")
    if src.kind == "manual":
        return False
    why = None
    data = rec.spec.model_dump()
    if tech_conflict(pm, rec.spec.panel_tech) and rec.source_of("panel_tech").kind != "panel_datasheet":
        why = f"面板型號推出的面板技術和「{rec.spec.panel_tech}」不同"
    elif review_domain(src.url) and not page_about(rec.spec.brand, rec.spec.model, src.url):
        why = "面板型號出自在講別款機型的評測頁"
    elif is_edid_code(pm):
        why = "EDID 識別碼不是面板料號"
        dec = decode(pm)
        if dec and not data.get("panel_maker") and rec.source_of("panel_maker").kind != "manual":
            data["panel_maker"] = dec["maker"]
            data["evidence"]["panel_maker"] = data["evidence"].get("panel_model") or pm
            if "panel_model" in rec.field_sources:
                rec.field_sources["panel_maker"] = rec.field_sources["panel_model"]
    if not why:
        return False
    data["panel_model"] = None
    data["evidence"].pop("panel_model", None)
    rec.field_sources.pop("panel_model", None)
    rec.corroborated.pop("panel_model", None)
    dropped = []
    msrc = rec.source_of("panel_maker")
    if not why.startswith("EDID") and data.get("panel_maker") and msrc.kind != "manual" and src.url and msrc.url == src.url:
        data["panel_maker"] = None  # 面板廠和型號出自同一個配錯的頁面，一起不採用
        data["evidence"].pop("panel_maker", None)
        rec.field_sources.pop("panel_maker", None)
        dropped.append("panel_maker")
    if not is_edid_code(pm):
        for f in list(rec.panel_spec_fields):
            if f in data and rec.source_of(f).kind != "manual":
                data[f] = None
                data["evidence"].pop(f, None)
                rec.field_sources.pop(f, None)
                dropped.append(f)
        rec.panel_spec_fields = []
        rec.flags = [x for x in rec.flags if not x.startswith(f"部分規格來自面板 {pm} ")]
    rec.spec = PanelSpec(**data)
    note = f"{why}，面板型號不採用：{pm}（出處 {(src.url or '')[:70]}）" + (f"；跟著拿掉：{'、'.join(dropped)}" if dropped else "")
    if note not in rec.flags:
        rec.flags.append(note)
    return True


def recheck_brightness(rec: PanelRecord) -> bool:
    """舊資料套用 SDR／HDR 峰值規則（DI-021）：人工更正、面板原廠規格的欄位不動；搬移時出處跟著搬。"""
    keep = {f for f, fs in rec.field_sources.items() if fs.kind in ("manual", "panel_datasheet")} | set(rec.panel_spec_fields)
    spec, fl, moves = derive.clean_brightness(rec.spec, keep)
    if not moves:
        return False
    for old, new in moves.items():
        src = rec.field_sources.pop(old, None)
        corr = rec.corroborated.pop(old, None)
        if new:
            if src:
                rec.field_sources[new] = src
            if corr:
                rec.corroborated[new] = corr
    rec.spec = spec
    rec.flags += [f for f in fl if f not in rec.flags]
    return True


def recheck_product(rec: PanelRecord) -> bool:
    """舊資料套用「只收筆電」與價格規則：平板、外接螢幕改成待確認（E，不進報告）；促銷價、幣別重新判斷。回傳是否有變更。"""
    changed = False
    from .extract import normalize_identity
    fixed = normalize_identity(rec.spec)
    if (fixed.brand, fixed.model) != (rec.spec.brand, rec.spec.model):
        rec.spec = rec.spec.model_copy(update={"brand": fixed.brand, "model": fixed.model})
        changed = True
    if rec.confidence != Confidence.E and not any(fs.kind == "manual" for fs in rec.field_sources.values()):
        why = derive.non_laptop_reason(rec.spec, rec.source_url)
        if why:
            rec.confidence = Confidence.E
            rec.flags.append(f"不是筆電，改為待確認、不列入報告（{why}）")
            changed = True
    price_src = rec.source_of("price") if rec.spec.price else None
    if price_src and price_src.kind != "manual" and derive.deal_page(price_src.url):
        # 促銷文章的價格不收（新規則套用到舊資料；12/5 稽核）
        data = rec.spec.model_dump()
        data["price"] = data["price_currency"] = None
        data["evidence"].pop("price", None)
        data["evidence"].pop("price_currency", None)
        rec.spec = PanelSpec(**data)
        rec.field_sources.pop("price", None)
        rec.field_sources.pop("price_currency", None)
        note = f"促銷文章的價格不收：{(price_src.url or '')[:80]}"
        if note not in rec.flags:
            rec.flags.append(note)
        changed = True
    if rec.spec.price and rec.source_of("price").kind != "manual":
        cleaned, fl = derive.clean_price(rec.spec)
        if cleaned.price != rec.spec.price or cleaned.price_currency != rec.spec.price_currency:
            rec.spec = cleaned
            rec.flags += [f for f in fl if f not in rec.flags]
            if cleaned.price is None:
                rec.field_sources.pop("price", None)
            changed = True
    return changed


def rederive_all(db: DB) -> int:
    """衍生規格規則更新後，重算全部紀錄（PPI、實際尺寸、型號推算等），並套用最新的原文數值檢查。回傳有變動的筆數。"""
    n = 0
    for rec in db.all_panels():
        before = rec.model_dump_json()
        recheck_values(rec)
        recheck_panel_model(rec)
        recheck_brightness(rec)
        recheck_product(rec)
        rec = _derived(rec)
        if rec.model_dump_json() != before:
            db.put_panel(rec)
            n += 1
    return n


def _domain(url: str | None) -> str:
    from urllib.parse import urlsplit
    host = urlsplit(url or "").netloc.lower()
    return host[4:] if host.startswith("www.") else host


def merge_panel(db: DB, spec: PanelSpec, conf: Confidence, article: RawArticle, flags: list[str],
                use_article_date: bool = True) -> PanelEvent | None:
    key = panel_key(spec)
    now = utcnow()
    existing = find_existing(db, spec, article.url)
    here = FieldSource(url=article.url, source=article.source, conf=conf, at=now)
    if existing is None:
        if db.get_panel(key):  # 同一個代碼已被另一個螢幕選配使用（例如刷新率不同）→ 加上區別
            base, n = key, 2
            tag = f"{spec.refresh_hz:g}hz" if spec.refresh_hz else ("touch" if spec.touch else "opt")
            if derive.different_generation(db.get_panel(key).spec, spec):  # 不同世代：用世代當區別（DI-020）
                g = derive.generation_marks(spec)
                tag = next((f"{k[0]}{g[k]}" for k in ("year", "gen", "cpu", "num", "launch") if k in g), tag)
            key = f"{base}|{tag}"
            while db.get_panel(key):
                key, n = f"{base}|{tag}{n}", n + 1
        filled = {f: here for f in SPEC_FIELDS if f not in ("brand", "model")
                  and getattr(spec, f) not in (None, [], "")}
        rec = _derived(PanelRecord(key=key, spec=spec, confidence=conf, source_url=article.url,
                                   source_name=article.source, first_seen=now, last_updated=now, flags=flags,
                                   announced=article.published or now, field_sources=filled))
        db.put_panel(rec)
        return PanelEvent(kind="new", record=rec)

    # 發表時間取最早的新聞日期（回溯找到較早的報導時往前修正；文章明寫的 launch_period 另外優先）
    if use_article_date and article.published and (existing.announced is None or article.published < existing.announced):
        existing.announced = article.published
        db.put_panel(existing)
    old = existing.spec.model_dump()
    new = spec.model_dump()
    changes: dict[str, list] = {}
    for f in SPEC_FIELDS:
        nv, ov = new.get(f), old.get(f)
        if nv in (None, [], ""):
            continue
        identity = f in ("brand", "model")
        src = existing.source_of(f)
        if src.kind == "manual" and not identity:
            continue  # 人工更正永遠優先（包含「確認是錯的、保持空白」）
        if ov in (None, [], ""):
            old[f] = nv
            changes[f] = [None, nv]
            if not identity:
                existing.field_sources[f] = here
        elif nv == ov:
            if identity:
                continue
            # 另一個獨立網站寫出相同數值 → 記為佐證（同網域不算）
            dom, sdom = _domain(article.url), src.domain
            if dom and dom != sdom and conf.rank >= Confidence.C.rank:
                seen = existing.corroborated.setdefault(f, [])
                if dom not in seen and len(seen) < 5:
                    seen.append(dom)
            # 更可信的來源證實同一數值 → 欄位出處升級（原來源改列佐證）
            if conf.rank > src.conf.rank and src.kind != "manual":
                existing.field_sources[f] = here
                seen = existing.corroborated.setdefault(f, [])
                if dom in seen:
                    seen.remove(dom)
                if sdom and sdom not in seen and sdom != dom:
                    seen.append(sdom)
        else:
            # 欄位層級比較：只有比「這個欄位目前來源」更可信才覆蓋
            frank = src.conf.rank if not identity else existing.confidence.rank
            if conf.rank > frank:
                old[f] = nv
                changes[f] = [ov, nv]
                if not identity:
                    existing.field_sources[f] = here
                    existing.corroborated.pop(f, None)
            elif conf.rank == frank:
                existing.flags.append(f"來源數值不一致：{f}（{ov} vs {nv}，"
                                      f"{src.domain or src.source} vs {_domain(article.url) or article.source}）")
    old["evidence"] = {**existing.spec.evidence, **{k: v for k, v in spec.evidence.items() if k in changes}}

    rumor_confirmed = existing.confidence == Confidence.D and conf.rank >= Confidence.C.rank
    if not changes and not rumor_confirmed:
        db.put_panel(existing)  # 保留新的衝突標記
        return None

    if conf.rank > existing.confidence.rank:
        existing.confidence = conf
        existing.source_url, existing.source_name = article.url, article.source
    existing.spec = PanelSpec(**old)
    existing.last_updated = now
    existing.flags = list(dict.fromkeys(existing.flags + flags))[-20:]
    rec = _derived(existing)
    db.put_panel(rec)
    return PanelEvent(kind="rumor_confirmed" if rumor_confirmed else "updated", record=rec, changes=changes)


def consolidate(db: DB) -> int:
    """合併資料庫中其實是同一款的重複紀錄（例如名稱多了料號）。回傳合併掉的筆數。"""
    recs = sorted(db.all_panels(), key=lambda r: (-r.confidence.rank, -_richness(r.spec)))
    kept: list[PanelRecord] = []
    removed = 0
    for r in recs:
        target = next((k for k in kept if compatible(k.spec, r.spec)
                       and not (k.source_url == r.source_url and distinct_option(k.spec, r.spec))), None)
        if target is None:
            kept.append(r)
            continue
        data = target.spec.model_dump()
        for f in SPEC_FIELDS:
            if data.get(f) in (None, [], "") and getattr(r.spec, f) not in (None, [], ""):
                data[f] = getattr(r.spec, f)
        data["evidence"] = {**r.spec.evidence, **target.spec.evidence}
        for f in SPEC_FIELDS:
            if f not in target.field_sources and getattr(target.spec, f) in (None, [], "") and data.get(f) not in (None, [], ""):
                target.field_sources[f] = r.source_of(f)
        for f, doms in r.corroborated.items():
            seen = target.corroborated.setdefault(f, [])
            seen += [d for d in doms if d not in seen][:max(0, 5 - len(seen))]
        target.spec = PanelSpec(**data)
        target.first_seen = min(target.first_seen, r.first_seen)
        target.flags = list(dict.fromkeys(target.flags + r.flags))[-20:]
        db.put_panel(_derived(target))
        db.conn.execute("DELETE FROM panels WHERE key = ?", (r.key,))
        db.record_move(r.key, target.key)  # DI-066：網頁的筆記、關注照這張表找到現在那一筆
        removed += 1
    return removed


def _hash(*parts) -> str:
    return hashlib.sha1("|".join(_norm(p) for p in parts).encode()).hexdigest()[:16]


def ingest(db: DB, results: list[tuple[RawArticle, Extraction, list[str]]], tag: str | None = None) -> dict:
    """把萃取結果寫入資料庫並產生報告事件。回傳統計。"""
    stats = {"panel_new": 0, "panel_updated": 0, "rumor_confirmed": 0, "platform": 0, "fab": 0, "industry": 0,
             "merged": 0, "title_zh_missing": 0}
    for article, ex, flags in results:
        conf = confidence_for(article, ex.is_rumor)
        for spec in ex.panels:
            ev = merge_panel(db, spec, conf, article, flags, use_article_date=(tag != "watch"))
            if ev and ev.record.confidence != Confidence.E:
                if tag == "watch" and ev.kind == "new":
                    # 關注清單主動建檔的是既有機型，發表時間不明，不計入新聞當季
                    ev.record.announced = None
                    db.put_panel(ev.record)
                payload = ev.model_dump(mode="json")
                if tag:
                    payload["tag"] = tag
                db.add_event("panel", ev.kind, payload, conf.value, article.url, article.source)
                stats["panel_" + ev.kind if ev.kind != "rumor_confirmed" else "rumor_confirmed"] += 1
        title_zh = stored_title_zh(article.title, ex.title_zh)
        for t in ex.platform_techs:
            key = _hash(t.vendor, t.tech_name, t.event_type)
            if not db.has_recent_event(key):
                payload = t.model_dump(mode="json")
                payload["summary"] = to_zh_tw(payload.get("summary") or "")
                db.add_event("platform", t.event_type, payload, conf.value, article.url, article.source, key)
                stats["platform"] += 1
        for f in ex.fabs:
            key = _hash(f.maker, f.generation, f.technology, f.status)  # 同廠同世代同狀態視為同一則（廠區名稱各家報導寫法不一）
            if not db.has_recent_event(key):
                payload = f.model_dump(mode="json")
                payload["summary"] = to_zh_tw(payload.get("summary") or "")
                db.add_event("fab", f.status or "other", payload, conf.value, article.url, article.source, key)
                stats["fab"] += 1
        if ex.industry_note:
            key = _hash(article.title)
            if not db.has_recent_event(key):
                payload = {"note": to_zh_tw(ex.industry_note), "title": article.title}
                if title_zh:
                    payload["title_zh"] = title_zh
                db.add_event("industry", "note", payload, conf.value, article.url, article.source, key)
                stats["industry"] += 1
                if needs_title_zh(article.title) and not title_zh:
                    stats["title_zh_missing"] += 1
    stats["merged"] = consolidate(db)
    return stats
