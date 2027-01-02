"""報告分析：關鍵數字、亮點、週對週比較、技術提及率、品牌 × 面板廠、傳聞追蹤。

所有數字都由資料庫計算，不經過 AI，避免編造。
"""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta
from statistics import median
from typing import Iterable, Optional

from .ihv import _low
from .schema import Confidence, PanelRecord, PanelSpec

# 追蹤的技術（名稱 → 判斷方式說明，給報告註腳用）
FEATURES = [
    ("OLED", "面板技術為 OLED"),
    ("Tandem OLED", "雙層疊層 OLED，亮度與壽命較高"),
    ("Mini LED", "Mini LED 背光 LCD"),
    ("高刷新 240Hz+", "刷新率 240Hz 以上"),
    ("高解析 2.8K+", "水平解析度 2880 以上"),
    ("低刷新節能", "LTPO、1Hz 或動態刷新等節能技術"),
    ("DC 調光／低閃爍", "DC 調光、高頻 PWM 或無閃爍認證"),
    ("平台顯示節能", "LRR、UBRR、DPST、OPST、PSR、Panel Replay 等平台節能技術"),
    ("HDR 認證", "VESA DisplayHDR 等認證"),
    ("觸控", "支援觸控"),
]


# 規格完整度的 13 項重點欄位（標籤 → 判斷是否已知）
KEY_FIELDS = [
    ("尺寸", lambda r: bool(r.spec.size_inch or r.size_inferred)),
    ("解析度", lambda r: bool(r.spec.res_w and r.spec.res_h)),
    ("面板技術", lambda r: bool(r.spec.panel_tech)),
    ("刷新率", lambda r: bool(r.spec.refresh_hz)),
    ("亮度", lambda r: bool(r.spec.sdr_nits or r.spec.hdr_peak_nits)),
    ("色域", lambda r: bool(r.spec.srgb_pct or r.spec.dci_p3_pct or r.spec.adobe_rgb_pct or r.spec.ntsc_pct)),
    ("面板廠", lambda r: bool(r.maker)),
    ("面板型號", lambda r: bool(r.spec.panel_model)),
    ("反應時間", lambda r: bool(r.spec.response_ms)),
    ("調光方式", lambda r: bool(r.spec.dimming or r.spec.pwm_hz or r.spec.eye_care)),
    ("表面處理", lambda r: bool(r.spec.surface)),
    ("色準或 HDR", lambda r: bool(r.spec.delta_e or r.spec.certifications or r.spec.hdr_formats)),
    ("觸控", lambda r: r.spec.touch is not None),
]


def missing_fields(rec: PanelRecord) -> list[str]:
    return [label for label, known in KEY_FIELDS if not known(rec)]


def completeness(rec: PanelRecord) -> tuple[int, int]:
    """回傳（已知項數, 總項數）。"""
    total = len(KEY_FIELDS)
    return total - len(missing_fields(rec)), total


def model_identities(records) -> dict:
    """分析頁「每款一筆」用的機型身分（DI-092，12-29）：同品牌、同 model_norm 的紀錄再依世代分開
    （年份、Gen、M 晶片、Dell 型號數字不同就是不同款）；沒寫世代的那筆併進第一個不衝突的世代。
    回傳 {id(紀錄): (品牌, model_norm, 世代組號)}。"""
    from .verify import _norm, model_norm
    from .derive import different_generation
    from .brands import canonical_brand
    groups: dict = {}
    out: dict = {}
    for r in sorted(records, key=lambda x: (x.key or "", x.first_seen)):
        base = (_norm(canonical_brand(r.spec.brand)), model_norm(r.spec))
        clusters = groups.setdefault(base, [])
        for i, members in enumerate(clusters):
            if not any(different_generation(m, r.spec) for m in members):
                members.append(r.spec)
                out[id(r)] = base + (i,)
                break
        else:
            clusters.append([r.spec])
            out[id(r)] = base + (len(clusters) - 1,)
    return out


def mature_completeness(records: list[PanelRecord], now: datetime, min_days: int = 30, max_days: int = 120) -> tuple[Optional[float], int]:
    """上市滿 30 天（且 120 天內）機型的平均完整度，以每款資料最完整的選配計算。回傳（比例, 款數）。"""
    records = list(records)
    ids = model_identities(records)  # DI-092：同機型不同世代不合在一起
    best: dict = {}
    for r in records:
        age = now - r.first_seen
        if r.confidence.rank >= Confidence.C.rank and timedelta(days=min_days) <= age <= timedelta(days=max_days):
            k = ids[id(r)]
            best[k] = max(completeness(r)[0], best.get(k, 0))
    if not best:
        return None, 0
    return sum(best.values()) / (len(best) * len(KEY_FIELDS)), len(best)


def to_fill(records: list[PanelRecord], now: datetime, days: int = 45, top: int = 5) -> list[dict]:
    """待補清單：近期機型中，重點欄位缺最多的幾款。"""
    records = list(records)
    ids = model_identities(records)  # DI-092：同機型不同世代不合在一起
    best: dict = {}
    for r in records:
        if r.first_seen >= now - timedelta(days=days) and r.confidence.rank >= Confidence.C.rank:
            k = ids[id(r)]
            if k not in best or completeness(r)[0] > completeness(best[k])[0]:
                best[k] = r  # 同機型多種選配時，以資料最完整的那筆代表
    recent = sorted(best.values(), key=lambda r: (completeness(r)[0], -r.first_seen.timestamp()))
    return [{"name": f"{r.spec.brand} {r.spec.model}", "score": "%d/%d" % completeness(r),
             "missing": "、".join(missing_fields(r)[:6])} for r in recent[:top]]


def field_gap_rates(records: list[PanelRecord]) -> dict:
    """192：各重點欄位（KEY_FIELDS）的缺漏率，逐筆紀錄計算（不合併同機型選配）。
    分母為 0 時 pct 為 None（頁面寫「沒有資料，無法計算」，不顯示 0%）。"""
    recs = list(records)
    total = len(recs)
    rows = []
    for label, known in KEY_FIELDS:
        miss = sum(1 for r in recs if not known(r))
        rows.append({"label": label, "missing": miss, "total": total,
                     "pct": round(miss / total * 100, 1) if total else None})
    return {"total": total, "rows": rows}


def features(spec: PanelSpec) -> set[str]:
    """判斷一筆規格提到了哪些追蹤中的技術。"""
    tech = _low(spec.panel_tech)
    out = set()
    if "oled" in tech:
        out.add("OLED")
    if "tandem" in tech or "tandem" in _low(spec.low_power_tech) or "雙層" in tech or "双层" in tech:
        out.add("Tandem OLED")
    if "mini" in tech or "mini" in _low(spec.backlight) or spec.mini_led_zones:
        out.add("Mini LED")
    if spec.refresh_hz and spec.refresh_hz >= 240:
        out.add("高刷新 240Hz+")
    if spec.res_w and spec.res_w >= 2880:
        out.add("高解析 2.8K+")
    from .ihv import low_refresh
    if low_refresh(spec):
        out.add("低刷新節能")
    care = _low(spec.dimming) + " " + _low(spec.eye_care)
    if "dc" in care or "flicker" in care or "無閃" in care or "无闪" in care or (spec.pwm_hz and spec.pwm_hz >= 1000):
        out.add("DC 調光／低閃爍")
    if "displayhdr" in _low(spec.certifications) or "hdr" in _low(spec.certifications):
        out.add("HDR 認證")
    if spec.display_power_tech:
        out.add("平台顯示節能")
    if spec.touch:
        out.add("觸控")
    return out


def _brightness(spec: PanelSpec) -> Optional[float]:
    return spec.hdr_peak_nits or spec.sdr_nits


def kpis(rows: list[dict]) -> list[dict]:
    """報告開頭的關鍵數字。rows 為本期新機型卡片資料。"""
    recs = [r["rec"] for r in rows]
    known = [r for r in recs if r.spec.panel_tech]
    oled = sum(1 for r in known if "OLED" in features(r.spec))
    makers = Counter(r.maker for r in recs if r.maker)
    refresh = [r.spec.refresh_hz for r in recs if r.spec.refresh_hz]
    out = [{"label": "新機型", "value": str(len(recs)), "note": "款"}]
    out.append({"label": "OLED 占比", "value": f"{oled / len(known):.0%}" if known else "—",
                "note": f"{len(known)} 款有標示面板技術" if known else "資料不足"})
    if makers:
        name, n = makers.most_common(1)[0]
        out.append({"label": "供貨最多面板廠", "value": name, "note": f"{n} 款"})
    else:
        out.append({"label": "供貨最多面板廠", "value": "—", "note": "本期報導未提及"})
    out.append({"label": "刷新率中位數", "value": f"{median(refresh):g}Hz" if refresh else "—",
                "note": f"{len(refresh)} 款有標示" if refresh else "資料不足"})
    if recs:
        scores = [completeness(r) for r in recs]
        avg = sum(k for k, _ in scores) / sum(t for _, t in scores)
        out.append({"label": "平均規格完整度", "value": f"{avg:.0%}", "note": f"每款 {scores[0][1]} 項重點規格"})
    return out


def standouts(rows: list[dict], db_records: Iterable[PanelRecord], period_start: datetime) -> tuple[list[str], dict[str, list[str]]]:
    """本期亮點：最高刷新率、最亮、最高 PPI、首見技術。

    回傳（亮點句子清單, {紀錄 key: [卡片標籤]}）。
    """
    tags: dict[str, list[str]] = {}
    lines = []

    def tag(rec, text):
        tags.setdefault(rec.key, []).append(text)

    def name(rec):
        return f"{rec.spec.brand} {rec.spec.model}"

    recs = [r["rec"] for r in rows]
    with_refresh = [r for r in recs if r.spec.refresh_hz]
    if with_refresh:
        best = max(r.spec.refresh_hz for r in with_refresh)
        tops = [r for r in with_refresh if r.spec.refresh_hz == best]
        more = f" 等 {len(tops)} 款" if len(tops) > 1 else ""
        lines.append(f"最高刷新率：{name(tops[0])}{more}，{best:g}Hz")
        for t in tops:
            tag(t, "最高刷新率")
    with_b = [r for r in recs if _brightness(r.spec)]
    if with_b:
        top = max(with_b, key=lambda r: _brightness(r.spec))
        kind = "HDR 峰值" if top.spec.hdr_peak_nits else "亮度"
        lines.append(f"最亮：{name(top)}，{kind} {_brightness(top.spec):g} nits")
        tag(top, "最亮")
    with_ppi = [r for r in recs if r.ppi]
    if with_ppi:
        top = max(with_ppi, key=lambda r: r.ppi)
        lines.append(f"像素密度最高：{name(top)}，{top.ppi:g} PPI")
        tag(top, "最高 PPI")
    # 首見：這項技術在本期之前的紀錄中從未出現
    before = set()
    for r in db_records:
        if r.first_seen < period_start:
            before |= features(r.spec)
    if before:  # 資料庫有歷史資料時才判斷，避免第一週全部都是「首見」
        seen_now = {}
        for r in recs:
            for f in features(r.spec) - before:
                seen_now.setdefault(f, r)
        for f, r in seen_now.items():
            lines.append(f"首見技術：{f}（{name(r)}）")
            tag(r, f"首見 {f}")
    return lines, tags


def _model_count(recs: list[PanelRecord]) -> int:
    """DI-107：「新機型數」數機型（同一款的不同螢幕選配算一款），和週報信頭卡片、group_by_model 同一套比對。"""
    from .verify import _norm, model_norm
    return len({(_norm(r.spec.brand), model_norm(r.spec)) for r in recs})


def _period_stats(recs: list[PanelRecord]) -> dict:
    known = [r for r in recs if r.spec.panel_tech]
    refresh = [r.spec.refresh_hz for r in recs if r.spec.refresh_hz]
    sdr = [r.spec.sdr_nits for r in recs if r.spec.sdr_nits]
    n_models = _model_count(recs)
    return {
        "新機型數": (n_models, n_models),
        "OLED 占比": ((sum(1 for r in known if "OLED" in features(r.spec)) / len(known)) if known else None, len(known)),
        "刷新率中位數": (median(refresh) if refresh else None, len(refresh)),
        "SDR 亮度中位數": (median(sdr) if sdr else None, len(sdr)),
    }


def week_over_week(records: list[PanelRecord], period_start: datetime, days: int = 7,
                   prev_start: datetime | None = None, cur: list[PanelRecord] | None = None,
                   prev: list[PanelRecord] | None = None, min_n: int = 0) -> list[dict] | None:
    """本期與前一期比較。前一期沒有資料時回傳 None（資料累積中）。prev_start：上一期起點（DI-089：上上次寄出時間）。
    DI-107（12-29）：cur／prev 直接給「本期新機」「上一期新機」的紀錄（週報用，和信頭同一套排除規則）；
    沒給才照舊用 first_seen 篩（網頁版的最近 7 天）。min_n：任一邊樣本少於這個數就不畫箭頭，只寫樣本太少。"""
    prev_start = prev_start or period_start - timedelta(days=days)
    if cur is None:
        cur = [r for r in records if r.first_seen >= period_start and r.confidence.rank >= Confidence.C.rank]
    if prev is None:
        prev = [r for r in records if prev_start <= r.first_seen < period_start and r.confidence.rank >= Confidence.C.rank]
    if not prev:
        return None
    a, b = _period_stats(cur), _period_stats(prev)
    out = []
    for k in a:
        (now_v, n_now), (old_v, n_old) = a[k], b[k]
        fmt = (lambda v: f"{v:.0%}") if "占比" in k else (lambda v: f"{v:g}" + ("Hz" if "刷新" in k else " nits" if "亮度" in k else ""))
        if now_v is None or old_v is None:
            arrow, delta = "", ""
        elif min(n_now, n_old) < min_n:
            arrow, delta = "", f"樣本太少（{min(n_now, n_old)} 款），不比較"
        else:
            diff = now_v - old_v
            arrow = "▲" if diff > 0 else "▼" if diff < 0 else "＝"
            delta = (f"{diff * 100:+.0f} 個百分點" if "占比" in k else f"{diff:+g}")
        out.append({"metric": k, "now": fmt(now_v) if now_v is not None else "—",
                    "prev": fmt(old_v) if old_v is not None else "—", "arrow": arrow, "delta": delta,
                    "n_now": n_now, "n_prev": n_old})
    return out


def tech_mentions(records: list[PanelRecord], period_start: datetime, compare_days: int = 30,
                  cur: list[PanelRecord] | None = None, base: list[PanelRecord] | None = None) -> list[dict]:
    """技術提及率：本期新機型中有多少比例提到該技術，對照前 30 天。

    「提及率」而非「採用率」：報導沒提到不代表沒有。
    DI-107：週報傳 cur（本期新機）與 base（前 30 天寄出過的新機），和信頭的新機同一套規則。
    """
    if cur is None:
        cur = [r for r in records if r.first_seen >= period_start and r.confidence.rank >= Confidence.C.rank]
    if base is None:
        base = [r for r in records if period_start - timedelta(days=compare_days) <= r.first_seen < period_start
                and r.confidence.rank >= Confidence.C.rank]
    out = []
    for f, desc in FEATURES:
        c = sum(1 for r in cur if f in features(r.spec))
        b = sum(1 for r in base if f in features(r.spec))
        if not c and not b:
            continue
        out.append({"feature": f, "desc": desc, "count": c,
                    "share": f"{c / len(cur):.0%}" if cur else "—",
                    "base_share": f"{b / len(base):.0%}" if base else "—"})
    return out


def brand_maker_matrix(records: list[PanelRecord], top_brands: int = 8) -> dict | None:
    """品牌 × 面板廠（累積全部紀錄，含型號推算）。"""
    pairs = Counter((r.spec.brand, r.maker) for r in records if r.maker and r.spec.brand)
    if not pairs:
        return None
    brands = [b for b, _ in Counter(b for (b, _m) in pairs.elements()).most_common(top_brands)]
    makers = [m for m, _ in Counter(m for (_b, m) in pairs.elements()).most_common()]
    rows = [{"brand": b, "cells": [pairs.get((b, m), 0) for m in makers]} for b in brands]
    inferred = sum(1 for r in records if r.panel_maker_inferred)
    return {"makers": makers, "rows": rows, "total": sum(pairs.values()), "inferred": inferred}


def rumor_tracker(records: list[PanelRecord], now: datetime, days: int = 90) -> list[dict]:
    """尚未證實的傳聞（近 90 天）。"""
    out = []
    for r in records:
        if r.confidence == Confidence.D and r.first_seen >= now - timedelta(days=days):
            out.append({"name": f"{r.spec.brand} {r.spec.model}",
                        "detail": " ".join(x for x in [r.spec.panel_tech or "", f"{r.spec.size_inch:g}\"" if r.spec.size_inch else "",
                                                       f"{r.spec.refresh_hz:g}Hz" if r.spec.refresh_hz else ""] if x),
                        "first_seen": r.first_seen.strftime("%Y-%m-%d"),
                        "days": (now - r.first_seen).days, "source_name": r.source_name, "source_url": r.source_url})
    return sorted(out, key=lambda x: x["first_seen"], reverse=True)


# DI-111（12-29）：名詞解釋只有這一份（信、Excel、網頁「怎麼用」、機型頁都用它；以前信和網頁各一份、寫法不同）。
# 名稱沿用網頁版；信那份獨有的平台縮寫（LRR、DPST、OPST、PSR、MUX、Evo、Copilot+）、DC 調光、G8.6 也併進來，一條不少。
TERMS = [
    ("OLED", "自發光：每個像素自己亮、不需要背光；黑色可以整個關掉，所以對比很高。同一畫面長時間顯示有烙印（殘影）風險。"),
    ("Tandem OLED（雙層 OLED）", "兩層發光層串疊。同樣亮度下每層電流較小，壽命與峰值亮度較好、也較省電；代價是成本較高。"),
    ("Mini LED", "仍是 LCD，背光改成大量小 LED、分區控制明暗（區域調光），亮度與對比比一般 LCD 好；亮的東西旁邊可能有光暈。"),
    ("LCD 與 IPS", "LCD 靠背光加液晶控制亮暗；IPS 是液晶排列方式之一，斜看色偏小，筆電最常見。"),
    ("LTPO", "低溫多晶氧化物背板（驅動像素的電晶體），刷新率可以降到很低（例如 1Hz），畫面不動時省電。"),
    ("IGZO（氧化物背板）", "用銦鎵鋅氧化物做的電晶體背板，漏電小，適合高解析度與低刷新率省電。"),
    ("刷新率（Hz）", "畫面每秒更新幾次。120Hz 以上捲動、遊戲較順；高刷新率面板通常也較耗電。"),
    ("VRR（可變刷新率）", "螢幕跟著顯示卡送出的張數調整刷新率，減少撕裂和卡頓；G-SYNC、FreeSync、Adaptive-Sync 都屬於這類。"),
    ("亮度（nits）", "nits＝cd/m²。SDR 亮度是一般畫面的亮度；HDR 峰值多半是小面積、短時間的最高亮度，兩個數字不能直接比。"),
    ("色域（sRGB、DCI-P3、Adobe RGB）", "能顯示的顏色範圍，數字是相對該標準的百分比；有的寫覆蓋率、有的寫面積比，不一定能直接比。"
     "sRGB 是網頁與一般內容的標準，DCI-P3 是電影業標準、比 sRGB 廣。"),
    ("色準 ΔE", "顯示的顏色和標準顏色差多少，越小越準，常以 ΔE<2 當肉眼難辨的門檻。各家量的色塊和軟體不同，不同來源只能參考。"),
    ("對比", "最亮和最暗的比值。OLED 黑色幾乎不亮，常寫 1,000,000:1，多半是行銷數字。"),
    ("PWM 調光", "用快速開關調暗螢幕。頻率越低，對閃爍敏感的人越容易不舒服；頻率越高越好。"),
    ("DC 調光", "直接調整電流控制亮度，不會閃爍。"),
    ("PPI（像素密度）", "每英吋幾個像素，由解析度和尺寸計算；解析度一樣時，螢幕越小 PPI 越高。"),
    ("面板料號", "面板廠給每一種面板的型號，查得到原廠規格；同一款筆電可能用不同廠的面板。"),
    ("EDID", "螢幕回報給電腦的識別資料，裡面有廠商代碼（例如 BOE、SDC）和產品代碼，可以用來判斷面板廠。"),
    ("LRR", "Intel Low Refresh Rate：畫面靜止或變化少時降低刷新率省電；不同版本的切換範圍與平順度不同。"),
    ("DPST", "Intel Display Power Saving Technology：依畫面內容調降背光並補償對比，降低 LCD 耗電。"),
    ("OPST", "Intel OLED Power Saving Technology：針對 OLED 面板的節能技術。"),
    ("PSR／Panel Replay", "面板自刷新：畫面不變時由面板自己維持影像，讓顯示輸出暫停以省電。"),
    ("MUX／Advanced Optimus", "獨顯直連：讓獨立顯示卡直接輸出到螢幕，遊戲延遲較低；一般 Optimus 經過內顯轉送。"),
    ("Intel Evo", "Intel 筆電認證，對螢幕、續航、喚醒速度等有最低要求。"),
    ("Copilot+ PC", "Microsoft 的 AI PC 認證，需要一定效能的 NPU。"),
    ("G8.6 世代線", "第 8.6 代面板產線，玻璃基板較大，切割筆電尺寸 OLED 比較有效率。"),
    ("可信度 A～E", "本站的標示：A 官方、B 實測（評測、拆機）、C 媒體報導、D 傳聞、E 待確認（不列進週報）。"),
    ("傳聞證實", "本站的分類：之前只有傳聞的機型，後來有官方或可信來源證實。"),
]
GLOSSARY = dict(TERMS)
# 信尾／Excel：報告裡出現哪些字才列哪個名詞（小寫比對）。DI-117：LRR、DPST、OPST、PSR 以前誤把整段說明當比對字，永遠列不出來
TERM_NEEDLES = {
    "OLED": ["oled"], "Tandem OLED（雙層 OLED）": ["tandem"], "Mini LED": ["mini led"], "LCD 與 IPS": ["ips"],
    "LTPO": ["ltpo"], "IGZO（氧化物背板）": ["igzo"], "VRR（可變刷新率）": ["sync", "vrr"], "亮度（nits）": ["nits"],
    "色域（sRGB、DCI-P3、Adobe RGB）": ["dci-p3", "srgb"], "色準 ΔE": ["δe"], "PWM 調光": ["pwm"], "DC 調光": ["dc 調光"],
    "PPI（像素密度）": ["ppi"], "LRR": ["lrr"], "DPST": ["dpst"], "OPST": ["opst"], "PSR／Panel Replay": ["psr", "panel replay"],
    "MUX／Advanced Optimus": ["獨顯直連", "mux"], "Intel Evo": ["evo"], "Copilot+ PC": ["copilot+"], "G8.6 世代線": ["8.6"],
}


def glossary_for(text: str) -> list[tuple[str, str]]:
    """只列出報告中實際出現的名詞（順序照 TERMS）。"""
    t = text.lower()
    return [(k, GLOSSARY[k]) for k, _ in TERMS if any(n in t for n in TERM_NEEDLES.get(k, []))]


# ---------- 季度趨勢 ----------
import re as _re


def quarter_of(rec: PanelRecord) -> Optional[str]:
    """機型屬於哪一季：優先用文章寫的發表／上市時間，其次用新聞發布日；關注清單的既有機型若無時間則不計。"""
    lp = rec.spec.launch_period or ""
    m = _re.search(r"(20\d\d)\D{0,3}[Qq]([1-4])", lp) or _re.search(r"[Qq]([1-4])\D{0,3}(20\d\d)", lp)
    if m:
        y, q = (m.group(1), m.group(2)) if m.group(1).startswith("20") else (m.group(2), m.group(1))
        return f"{y} Q{q}"
    m = _re.search(r"(20\d\d)[-/年.\s]*(\d{1,2})", lp)
    if m and 1 <= int(m.group(2)) <= 12:
        return f"{m.group(1)} Q{(int(m.group(2)) - 1) // 3 + 1}"
    if rec.announced:
        d = _tw_date(rec.announced)  # DI-094：台灣時間 1/1 凌晨發表的算新的一季
        return f"{d.year} Q{(d.month - 1) // 3 + 1}"
    return None


def _size_bucket(r):
    if r.spec.product_type == "aio":
        return "AIO"
    s = r.size_corrected or r.spec.size_inch or r.size_inferred
    if not s:
        return None
    if s < 13.9:
        return "13 吋以下"
    if s < 15.0:
        return "14 吋級"
    if s < 16.0:
        return "15.6 吋級"
    if s < 17.0:
        return "16 吋級"
    return "17–18 吋"


def _tech_bucket(r):
    f = features(r.spec)
    if "OLED" in f:
        return "OLED"
    if "Mini LED" in f:
        return "Mini LED"
    return "LCD" if r.spec.panel_tech else None


def _refresh_bucket(r):
    hz = r.spec.refresh_hz
    if not hz:
        return None
    return "60Hz" if hz <= 75 else "90–120Hz" if hz <= 120 else "144–180Hz" if hz < 240 else "240Hz 以上"


def _res_bucket(r):
    w = r.spec.res_w
    if not w:
        return None
    return "FHD 級" if w < 2200 else "2K–2.5K" if w < 2800 else "2.8K–3.2K" if w < 3400 else "4K 級"


def _aspect_bucket(r):
    a = r.aspect_ratio
    if a in ("16:10", "16:9", "3:2"):
        return a
    try:  # DI-096（12-29）：MacBook 的 2560x1664、3024x1964（約 1.54）在 3:2 和 16:10 之間，另成一桶，不算其他
        w, h = (int(x) for x in str(a).split(":"))
        if 1.52 <= max(w, h) / min(w, h) <= 1.58:
            return "約 16:10"
    except (ValueError, ZeroDivisionError):
        pass
    return "其他" if a else None


def _surface_bucket(r):
    from .derive import surface_code
    c = surface_code(r.spec.surface)
    if not c:
        return None
    return "AGLR" if "AGLR" in c else "AG" if "AG" in c else "BV／AR" if ("BV" in c or "AR" in c) else c


# ---------- 價格帶 ----------
from .derive import DEFAULT_FX_TO_USD, price_usd  # noqa: E402

PRICE_CFG = {"fx": dict(DEFAULT_FX_TO_USD), "bands": [800, 1200, 1800, 2500]}


def configure_price(cfg: dict):
    """套用 config.yaml 的 price 設定（匯率與價格帶分界，美元）。"""
    pc = cfg.get("price") or {}
    PRICE_CFG["fx"] = {**DEFAULT_FX_TO_USD, **{k.upper(): float(v) for k, v in (pc.get("fx_to_usd") or {}).items()}}
    if pc.get("bands_usd"):
        PRICE_CFG["bands"] = sorted(int(b) for b in pc["bands_usd"])


def _k(n: int) -> str:
    return f"{n / 1000:g}K" if n >= 1000 else f"{n}"


def band_labels() -> list[str]:
    """價格帶名稱（美元，短寫法方便手機閱讀），例如 <$800、$800–1.2K、≥$2.5K。"""
    b = PRICE_CFG["bands"]
    return [f"<${_k(b[0])}"] + [f"${_k(lo)}–{_k(hi)}" for lo, hi in zip(b, b[1:])] + [f"≥${_k(b[-1])}"]


def rec_price_usd(r) -> float | None:
    return price_usd(r.spec.price, r.spec.price_currency, PRICE_CFG["fx"])


def _price_bucket(r):
    usd = rec_price_usd(r)
    if usd is None:
        return None
    labels, bands = band_labels(), PRICE_CFG["bands"]
    for i, edge in enumerate(bands):
        if usd < edge:
            return labels[i]
    return labels[-1]


def price_spec_matrix(records: list, min_priced: int = 3) -> dict | None:
    """價位帶 × 規格：各價位帶的機型數與 OLED、≥120Hz、≥2.5K、觸控比例，以及亮度中位數。

    以機型為單位：價格取各選配最低起價，規格取資料最完整的選配。有標價的機型不到 min_priced 款時不顯示。
    """
    from statistics import median
    records = list(records)
    ids = model_identities(records)  # DI-092：同機型不同世代不合在一起
    models: dict = {}
    for r in records:
        if r.confidence.rank < Confidence.C.rank:
            continue
        k = ids[id(r)]
        m = models.setdefault(k, {"best": r, "price": None})
        if completeness(r)[0] > completeness(m["best"])[0]:
            m["best"] = r
        usd = rec_price_usd(r)
        if usd and (m["price"] is None or usd < m["price"]):
            m["price"] = usd
    priced = [m for m in models.values() if m["price"]]
    if len(priced) < min_priced:
        return None
    labels, bands = band_labels(), PRICE_CFG["bands"]
    rows = []
    for i, label in enumerate(labels):
        lo = bands[i - 1] if i else 0
        hi = bands[i] if i < len(bands) else 10 ** 9
        ms = [m for m in priced if lo <= m["price"] < hi]
        if not ms:
            continue

        def share(pred, known):
            k = [m for m in ms if known(m["best"].spec)]
            return (round(100 * sum(1 for m in k if pred(m["best"])) / len(k)), len(k)) if k else (None, 0)
        sdr = [m["best"].spec.sdr_nits for m in ms if m["best"].spec.sdr_nits]
        rows.append({
            "band": label, "n": len(ms),
            "oled": share(lambda r: _tech_bucket(r) == "OLED", lambda s: bool(s.panel_tech)),
            "hz120": share(lambda r: (r.spec.refresh_hz or 0) >= 120, lambda s: bool(s.refresh_hz)),
            "res25": share(lambda r: (r.spec.res_w or 0) >= 2560, lambda s: bool(s.res_w)),
            "touch": share(lambda r: r.spec.touch is True, lambda s: s.touch is not None),
            "sdr": round(median(sdr)) if sdr else None,
            "examples": "、".join(f"{m['best'].spec.brand} {m['best'].spec.model}" for m in sorted(ms, key=lambda m: m["price"])[:3]),
        })
    return {"rows": rows, "priced": len(priced), "models": len(models)}


TREND_DIMENSIONS = [
    ("尺寸分布", _size_bucket, ["13 吋以下", "14 吋級", "15.6 吋級", "16 吋級", "17–18 吋", "AIO"]),
    ("面板技術", _tech_bucket, ["OLED", "Mini LED", "LCD"]),
    ("刷新率", _refresh_bucket, ["60Hz", "90–120Hz", "144–180Hz", "240Hz 以上"]),
    ("解析度", _res_bucket, ["FHD 級", "2K–2.5K", "2.8K–3.2K", "4K 級"]),
    ("長寬比", _aspect_bucket, ["16:10", "約 16:10", "16:9", "3:2", "其他"]),
    ("表面處理", _surface_bucket, ["AG", "AGLR", "BV／AR"]),
    ("面板廠", lambda r: r.maker, None),
    ("價格帶", _price_bucket, None),  # 分類名稱依 config 的價格帶分界，於 quarterly_trends 內排序
]


def launch_quarter_precise(rec: PanelRecord) -> bool:
    """文章是否寫明到「季」或「月」的上市時間（只寫年份不算）。"""
    lp = rec.spec.launch_period or ""
    return bool(_re.search(r"20\d\d\D{0,3}[Qq][1-4]|[Qq][1-4]\D{0,3}20\d\d|20\d\d[-/年.\s]*\d{1,2}", lp))


def quarterly_trends(records: list[PanelRecord], max_quarters: int = 4, min_models: int = 5,
                     eligible_keys: set | None = None) -> dict:
    """各季新機的規格分布與季對季變化（百分點）。以機型為單位，每款取資料最完整的選配。

    eligible_keys：統一口徑——只計入「回溯搜尋（新機發表新聞）找到的機型」與「文章寫明上市季度／月份」的機型。
    平常新聞會混進評測、討論與舊機型，若直接以蒐集日期計入當季，會讓當季的分布失真。
    """
    records = list(records)
    ids = model_identities(records)  # DI-092：同機型不同世代不合在一起
    best: dict = {}
    for r in records:
        q = quarter_of(r)
        if not q or r.confidence.rank < Confidence.C.rank:
            continue
        if eligible_keys is not None and r.key not in eligible_keys and not launch_quarter_precise(r):
            continue
        k = ids[id(r)]
        if k not in best or completeness(r)[0] > completeness(best[k])[0]:
            best[k] = r
    by_q: dict[str, list] = {}
    for r in best.values():
        by_q.setdefault(quarter_of(r), []).append(r)
    # 只列至少 3 款機型的季度（1～2 款的占比只會是 0% 或 100%，沒有參考價值）
    quarters = [q for q in sorted(by_q) if len(by_q[q]) >= min(3, min_models)][-max_quarters:]
    usable = [q for q in quarters if len(by_q[q]) >= min_models]
    dims = []
    for name, fn, order in TREND_DIMENSIONS:
        rows = []
        all_vals = Counter()
        for q in quarters:
            vals = Counter(v for v in (fn(r) for r in by_q[q]) if v)
            all_vals.update(vals)
            rows.append({"quarter": q, "n": sum(vals.values()), "counts": vals})
        if name == "價格帶":
            order = band_labels()
        buckets = order or [b for b, _ in all_vals.most_common(6)]
        buckets = [b for b in buckets if all_vals.get(b)]
        if not buckets:
            continue
        for row in rows:
            row["share"] = {b: (row["counts"].get(b, 0) / row["n"]) if row["n"] else None for b in buckets}
        shift = {}
        if len(rows) >= 2 and rows[-1]["n"] >= min_models and rows[-2]["n"] >= min_models:
            for b in buckets:
                shift[b] = round((rows[-1]["share"][b] - rows[-2]["share"][b]) * 100)
        dims.append({"name": name, "buckets": buckets, "rows": rows, "shift": shift})
    return {"quarters": quarters, "models": {q: len(by_q[q]) for q in quarters}, "usable": usable, "dims": dims,
            "comparable": len(usable) >= 2}


# ---------- 交叉分析（11/30 使用者回饋：趨勢之外，把不同規格交叉看）----------

def _brand_bucket(r):
    """品牌（第一個字是標準品牌時只取品牌，例如「Acer Swift Air 14」→ Acer）。"""
    from .extract import BRAND_CANON
    b = (r.spec.brand or "").strip()
    first = b.split()[0].lower() if b else ""
    return BRAND_CANON.get(first, b) or None


def _sdr_bucket(r):
    v = r.spec.sdr_nits
    if not v:
        return None
    return "<400 nits" if v < 400 else "400–599" if v < 600 else "600–999" if v < 1000 else "≥1000"


def _gamut_bucket(r):
    p3, srgb = r.spec.dci_p3_pct, r.spec.srgb_pct
    if p3:
        return "P3 ≥95%" if p3 >= 95 else "P3 70–94%" if p3 >= 70 else "P3 <70%"
    if srgb:
        return "sRGB ≥100%" if srgb >= 100 else "sRGB <100%"
    return None


def _touch_bucket(r):
    t = r.spec.touch
    return None if t is None else ("觸控" if t else "非觸控")


def _maker_bucket(r):
    return r.maker or None


def _cpu_bucket(r):
    from .ihv import cpu_vendor
    return cpu_vendor(r.spec)


def _gpu_bucket(r):
    from .ihv import gpu_vendor
    if not r.spec.gpu:
        return None
    return gpu_vendor(r.spec) or "內顯"


SIZE_ORDER = ["13 吋以下", "14 吋級", "15.6 吋級", "16 吋級", "17–18 吋", "AIO"]
TECH_ORDER = ["OLED", "Mini LED", "LCD"]

# 交叉分析的全部分類（11/30 使用者回饋：所有種類都要互相交叉）：(名稱, 分類函式, 固定順序；None＝依款數取前 8)
DIMENSIONS = [
    ("尺寸", _size_bucket, SIZE_ORDER),
    ("面板技術", _tech_bucket, TECH_ORDER),
    ("刷新率", _refresh_bucket, ["60Hz", "90–120Hz", "144–180Hz", "240Hz 以上"]),
    ("解析度", _res_bucket, ["FHD 級", "2K–2.5K", "2.8K–3.2K", "4K 級"]),
    ("長寬比", _aspect_bucket, ["16:10", "約 16:10", "16:9", "3:2", "其他"]),
    ("表面處理", _surface_bucket, None),
    ("SDR 亮度", _sdr_bucket, ["<400 nits", "400–599", "600–999", "≥1000"]),
    ("色域", _gamut_bucket, ["P3 ≥95%", "P3 70–94%", "P3 <70%", "sRGB ≥100%", "sRGB <100%"]),
    ("觸控", _touch_bucket, ["觸控", "非觸控"]),
    ("價格帶", _price_bucket, "price"),
    ("品牌", _brand_bucket, None),
    ("面板廠", _maker_bucket, None),
    ("處理器平台", _cpu_bucket, None),
    ("顯示卡", _gpu_bucket, None),
]


def _order(name, fn, order, models):
    if order == "price":
        return band_labels()
    if order is not None:
        return order
    c = Counter(v for v in (fn(r) for r in models) if v)
    return [k for k, _ in c.most_common(8)]


def cramers_v(rows: list[dict], cols: list[str]) -> float | None:
    """兩個分類的關聯強度（偏誤修正的 Cramér's V，0＝沒關係、1＝完全相關）。
    修正版會把小樣本「碰巧看起來很相關」的部分扣掉（Bergsma 2013）。"""
    n = sum(r["n"] for r in rows)
    col_tot = {c: sum(r["counts"].get(c, 0) for r in rows) for c in cols}
    cols = [c for c in cols if col_tot[c]]
    if n < 10 or len(rows) < 2 or len(cols) < 2:
        return None
    chi = 0.0
    for r in rows:
        for c in cols:
            e = r["n"] * col_tot[c] / n
            chi += (r["counts"].get(c, 0) - e) ** 2 / e
    rr, kk = len(rows), len(cols)
    phi2 = max(0.0, chi / n - (kk - 1) * (rr - 1) / (n - 1))
    rc, kc = rr - (rr - 1) ** 2 / (n - 1), kk - (kk - 1) ** 2 / (n - 1)
    d = min(kc - 1, rc - 1)
    return round((phi2 / d) ** 0.5, 2) if d > 0 else None


def cross_models(records: list[PanelRecord]) -> list[PanelRecord]:
    """交叉分析與綜合比較的口徑：資料庫內可信度 C 以上的機型，每款取資料最完整的選配（不限季度，樣本比季度趨勢大）。"""
    records = list(records)
    ids = model_identities(records)  # DI-092：同機型不同世代不合在一起
    best: dict = {}
    for r in records:
        if r.confidence.rank < Confidence.C.rank:
            continue
        k = ids[id(r)]
        if k not in best or completeness(r)[0] > completeness(best[k])[0]:
            best[k] = r
    return list(best.values())


def crosstab(models, rdim, cdim, min_row_n: int = 5, min_pairs: int = 10) -> dict | None:
    rname, rfn, rord = rdim
    cname, cfn, cord = cdim
    pairs = [(rfn(r), cfn(r)) for r in models]
    pairs = [(a, b) for a, b in pairs if a and b]
    if len(pairs) < min_pairs:
        return {"title": f"{rname} × {cname}", "base": len(pairs), "insufficient": True}
    rorder = [x for x in _order(rname, rfn, rord, models) if any(a == x for a, _ in pairs)]
    corder = [x for x in _order(cname, cfn, cord, models) if any(b == x for _, b in pairs)]
    pairs = [(a, b) for a, b in pairs if a in rorder and b in corder]
    rows = []
    for name in rorder:
        cnt = Counter(b for a, b in pairs if a == name)
        n = sum(cnt.values())
        if n:
            rows.append({"name": name, "n": n, "counts": cnt, "pct": {c: round(100 * cnt.get(c, 0) / n, 1) for c in corder}})
    if len(rows) < 2 or len(corder) < 2:
        return {"title": f"{rname} × {cname}", "base": len(pairs), "insufficient": True}
    total = len(pairs)
    overall = {c: round(100 * sum(1 for _, b in pairs if b == c) / total, 1) for c in corder}
    # 讀法：和整體比，差最多的那一格（只看 ≥min_row_n 款的列）
    best = None
    for r in rows:
        if r["n"] < min_row_n:
            continue
        for c in corder:
            d = r["pct"][c] - overall[c]
            if best is None or abs(d) > abs(best[0]):
                best = (d, r, c)
    finding = ""
    if best and abs(best[0]) >= 10:
        d, r, c = best
        finding = (f"「{r['name']}」的「{c}」占 {r['pct'][c]:g}%（{r['n']} 款），"
                   f"比整體的 {overall[c]:g}% {'高' if d > 0 else '低'} {abs(d):.0f} 個百分點。")
    elif best:
        finding = "各分類之間差異不大（和整體相差都在 10 個百分點以內）。"
    return {"title": f"{rname} × {cname}", "rname": rname, "cname": cname, "cols": corder, "rows": rows,
            "overall": overall, "base": total, "finding": finding, "v": cramers_v(rows, corder), "insufficient": False}


def cross_tables(models: list[PanelRecord], min_row_n: int = 5) -> list[dict]:
    """全部分類兩兩交叉（每對一次，列＝前面的分類）。依關聯強度由強到弱排；資料不足的排最後（insufficient=True）。"""
    out = []
    for i, a in enumerate(DIMENSIONS):
        for b in DIMENSIONS[i + 1:]:
            t = crosstab(models, a, b, min_row_n)
            if t:
                out.append(t)
    # 樣本 30 款以上的先排（依關聯強度），少於 30 款的放後面，資料不足的最後
    return sorted(out, key=lambda t: (t["insufficient"], t.get("base", 0) < 30, -(t.get("v") or 0)))


def association_matrix(tables: list[dict]) -> dict:
    """關聯總覽：分類 × 分類的 Cramér's V 與樣本數（對稱）。"""
    names = [d[0] for d in DIMENSIONS]
    cell = {}
    for t in tables:
        if not t["insufficient"] and t.get("v") is not None:
            cell[(t["rname"], t["cname"])] = cell[(t["cname"], t["rname"])] = (t["v"], t["base"])
    return {"names": names, "cell": cell}


PROFILE_COLS = [
    # (欄名, 分子條件, 分母條件)：百分比只算該規格有標示的機型
    ("OLED %", lambda r: _tech_bucket(r) == "OLED", lambda r: _tech_bucket(r)),
    ("Mini LED %", lambda r: _tech_bucket(r) == "Mini LED", lambda r: _tech_bucket(r)),
    ("144Hz 以上 %", lambda r: (r.spec.refresh_hz or 0) >= 144, lambda r: r.spec.refresh_hz),
    ("2.8K 以上 %", lambda r: (r.spec.res_w or 0) >= 2800, lambda r: r.spec.res_w),
    ("16:10 %", lambda r: r.aspect_ratio == "16:10", lambda r: r.aspect_ratio),
    ("觸控 %", lambda r: r.spec.touch is True, lambda r: r.spec.touch is not None),
    ("P3 ≥95% %", lambda r: (r.spec.dci_p3_pct or 0) >= 95, lambda r: r.spec.dci_p3_pct or r.spec.srgb_pct),
]


def profile_table(models: list[PanelRecord], min_n: int = 1) -> dict:
    """綜合比較：每個分類的每個值一列，用同一組指標比較（占比、亮度與價格中位數、資料完整度）。"""
    from statistics import median

    def summarize(ms):
        row = {"n": len(ms)}
        for name, num, den in PROFILE_COLS:
            base = [r for r in ms if den(r)]
            row[name] = round(100 * sum(1 for r in base if num(r)) / len(base)) if base else None
            row[name + "_n"] = len(base)
        b = [r.spec.sdr_nits for r in ms if r.spec.sdr_nits]
        p = [x for x in (rec_price_usd(r) for r in ms) if x]
        row["SDR 亮度中位數"], row["SDR 亮度中位數_n"] = (round(median(b)) if b else None), len(b)
        row["美元起價中位數"], row["美元起價中位數_n"] = (round(median(p)) if p else None), len(p)
        row["平均完整度 %"] = round(100 * sum(completeness(r)[0] / completeness(r)[1] for r in ms) / len(ms)) if ms else None
        return row

    cols = [c for c, _, _ in PROFILE_COLS] + ["SDR 亮度中位數", "美元起價中位數", "平均完整度 %"]
    groups = [{"dim": "全部", "name": "全部新機", **summarize(models)}]
    for name, fn, order in DIMENSIONS:
        for v in _order(name, fn, order, models):
            ms = [r for r in models if fn(r) == v]
            if len(ms) >= min_n:
                groups.append({"dim": name, "name": v, **summarize(ms)})
    return {"cols": cols, "rows": groups}


def median_table(models: list[PanelRecord]) -> list[dict]:
    """面板技術 × 尺寸：美元上市價與 SDR 亮度的中位數（各自只算有標示的機型）。"""
    from statistics import median
    out = []
    for size in ["13 吋以下", "14 吋級", "15.6 吋級", "16 吋級", "17–18 吋", "AIO"]:
        for tech in ["OLED", "Mini LED", "LCD"]:
            ms = [r for r in models if _size_bucket(r) == size and _tech_bucket(r) == tech]
            if not ms:
                continue
            p = [x for x in (rec_price_usd(r) for r in ms) if x]
            b = [r.spec.sdr_nits for r in ms if r.spec.sdr_nits]
            out.append({"size": size, "tech": tech, "n": len(ms),
                        "price": round(median(p)) if p else None, "price_n": len(p),
                        "sdr": round(median(b)) if b else None, "sdr_n": len(b)})
    return out


# ---------- Wave 3B：分析頁自訂期間（I36）、自訂維度（I37）、OLED 滲透率（156）、品牌各系列（157）；162 在 web.size_res_table ----------

PERIOD_CHOICES = [("", "全部期間"), ("7", "最近 7 天"), ("30", "最近 30 天"), ("90", "最近 90 天"),
                  ("180", "最近 180 天"), ("365", "最近一年")]


def _tw_date(d):
    """DI-094（12-29）：先換成台灣時間再取日期（沒寫時區的當 UTC）；UTC 晚上 4 點以後在台灣已經是隔天。"""
    if d is None:
        return None
    if not isinstance(d, datetime):
        return d
    from datetime import timezone
    from zoneinfo import ZoneInfo
    return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).astimezone(ZoneInfo("Asia/Taipei")).date()


def record_date(r: PanelRecord):
    """自訂期間用的日期：有發表日用發表日，否則用第一次看到的日期（台灣時間的日期，DI-094）。"""
    return _tw_date(r.announced or r.first_seen)


def parse_period(p: str = "", start: str = "", end: str = "", today=None) -> dict:
    """解析期間參數：p＝最近幾天（PERIOD_CHOICES）；或 start／end＝YYYY-MM-DD（優先於 p）。
    回傳 {"p","start","end","label","error"}；start／end 為 date 或 None（None＝不限）。日期寫錯時 error 說明，視為不限。"""
    from datetime import date
    today = today or datetime.now().date()
    out = {"p": "", "start": None, "end": None, "label": "全部期間", "error": ""}

    def _d(s):
        try:
            return date.fromisoformat((s or "").strip()) if (s or "").strip() else None
        except ValueError:
            out["error"] = f"日期「{s}」看不懂，請用 YYYY-MM-DD。"
            return None
    s, e = _d(start), _d(end)
    if s or e:
        if s and e and s > e:
            s, e = e, s
        out.update(start=s, end=e, label=f"{s.isoformat() if s else '最早'} ～ {e.isoformat() if e else '最新'}")
        return out
    labels = dict(PERIOD_CHOICES)
    if p in labels and p:
        out.update(p=p, start=today - timedelta(days=int(p) - 1), end=today, label=labels[p])
    return out


def in_period(records: list[PanelRecord], start=None, end=None) -> list[PanelRecord]:
    """期間內（含頭尾）且不是待確認（E）的紀錄。"""
    out = []
    for r in records:
        if r.confidence == Confidence.E:
            continue
        d = record_date(r)
        if d is None or (start and d < start) or (end and d > end):
            continue
        out.append(r)
    return out


def _dist(models, fn, order=None) -> dict:
    vals = [v for v in (fn(r) for r in models) if v]
    c = Counter(vals)
    keys = [k for k in (order or [k for k, _ in c.most_common(8)]) if c.get(k)]
    n = len(vals)
    return {"n": n, "rows": [{"name": k, "count": c[k], "pct": round(100 * c[k] / n)} for k in keys]}


def period_stats(records: list[PanelRecord], start=None, end=None) -> dict:
    """I36：自訂期間的統計（以機型為單位、C 以上、每款取資料最完整的選配）。期間內沒有機型時 empty=True。"""
    models = cross_models(in_period(records, start, end))
    if not models:
        return {"empty": True, "n": 0}
    feat = []
    for name, desc in FEATURES:
        cnt = sum(1 for r in models if name in features(r.spec))
        feat.append({"feature": name, "desc": desc, "count": cnt, "pct": round(100 * cnt / len(models))})
    sdr = [r.spec.sdr_nits for r in models if r.spec.sdr_nits]
    usd = [x for x in (rec_price_usd(r) for r in models) if x]
    tech = _dist(models, _tech_bucket, TECH_ORDER)
    oled = next((t for t in tech["rows"] if t["name"] == "OLED"), None)
    return {"empty": False, "n": len(models),
            "oled_pct": (oled["pct"] if oled else 0) if tech["n"] else None, "tech_n": tech["n"],
            "tech": tech, "size": _dist(models, _size_bucket, SIZE_ORDER),
            "refresh": _dist(models, _refresh_bucket, ["60Hz", "90–120Hz", "144–180Hz", "240Hz 以上"]),
            "features": feat,
            "sdr": round(median(sdr)) if sdr else None, "sdr_n": len(sdr),
            "usd": round(median(usd)) if usd else None, "usd_n": len(usd)}


DIM_NAMES = [d[0] for d in DIMENSIONS]


def custom_crosstab(records: list[PanelRecord], rname: str, cname: str, start=None, end=None) -> dict | None:
    """I37：使用者自選兩個分類（例如尺寸 × 刷新率）的交叉表，套用自訂期間。
    回傳 None＝沒選；{"error": ...}＝選錯或沒有資料；否則和 crosstab 同格式（樣本少也照列，只是不算關聯強度）。"""
    if not rname and not cname:
        return None
    dims = {d[0]: d for d in DIMENSIONS}
    if rname not in dims or cname not in dims:
        return {"error": "請從清單選兩個分類。"}
    if rname == cname:
        return {"error": "兩個分類要不一樣。"}
    models = cross_models(in_period(records, start, end))
    if not models:
        return {"error": "這段期間沒有資料。", "empty": True}
    t = crosstab(models, dims[rname], dims[cname], min_pairs=2)
    if not t or t.get("insufficient"):
        base = (t or {}).get("base", 0)
        return {"error": f"這段期間同時有「{rname}」和「{cname}」資料的機型只有 {base} 款，至少要兩種「{rname}」、兩種「{cname}」才排得出表。",
                "empty": base == 0}
    return t


def _next_q(q: str) -> str:
    y, n = int(q[:4]), int(q[-1])
    return f"{y + 1} Q1" if n == 4 else f"{y} Q{n + 1}"


def oled_trend(qt: dict | None) -> dict | None:
    """156：用季度趨勢的「面板技術」分布算各季 OLED 占比。
    季度之間沒有資料（或那季沒有面板技術資料）時 pct=None——留空，不補 0。"""
    if not qt or not qt.get("quarters"):
        return None
    dim = next((d for d in qt.get("dims") or [] if d["name"] == "面板技術"), None)
    by_q = {r["quarter"]: r for r in (dim or {}).get("rows") or []}
    qs = list(qt["quarters"])
    full, q = [], qs[0]
    while q <= qs[-1] and len(full) < 40:
        full.append(q)
        q = _next_q(q)
    rows = []
    for q in full:
        r = by_q.get(q)
        n = r["n"] if r else 0
        oled = r["counts"].get("OLED", 0) if r else 0
        rows.append({"quarter": q, "n": n, "oled": oled, "pct": round(100 * oled / n) if n else None})
    if not any(r["pct"] is not None for r in rows):
        return None
    return {"rows": rows}


def _series_word(r: PanelRecord) -> str | None:
    """157：品牌內的「系列」＝型號第一個字（品牌欄位多寫的字先接到型號前面）。
    例：Asus Zenbook 14 → Zenbook；brand=「Acer Swift」model=「Air 14」→ Swift。純數字或看不出來回傳 None。"""
    brand_raw = (r.spec.brand or "").split()
    words = brand_raw[1:] + (r.spec.model or "").split()
    for w in words:
        w2 = w.strip("()（）[],-–")
        if w2 and not _re.fullmatch(r"[\d.]+(\"|吋|inch)?", w2, _re.I):
            return w2[:1].upper() + w2[1:] if w2.islower() else w2
    return None


def brand_list(records: list[PanelRecord]) -> list[tuple[str, int]]:
    c = Counter(b for b in (_brand_bucket(r) for r in cross_models(in_period(records))) if b)
    return sorted(c.items(), key=lambda x: (-x[1], x[0].lower()))


def brand_series(records: list[PanelRecord], brand: str, start=None, end=None) -> dict | None:
    """157：同一品牌內各系列並排（款數、尺寸、OLED 占比、刷新率、亮度、價格中位數、例子）。
    只有一個系列時 only_one=True；品牌沒有資料時 rows 為空。不做同系列前後代（那是 Batch 2A 的機型頁）。"""
    if not brand:
        return None
    models = [r for r in cross_models(in_period(records, start, end)) if (_brand_bucket(r) or "").lower() == brand.lower()]
    groups: dict[str, list] = {}
    for r in models:
        s = _series_word(r)
        if s:
            groups.setdefault(s.lower(), []).append(r)
    rows = []
    for ms in groups.values():
        name = Counter(_series_word(r) for r in ms).most_common(1)[0][0]
        sizes = sorted({round(s, 1) for s in ((r.size_corrected or r.spec.size_inch or r.size_inferred) for r in ms) if s})
        tech = [r for r in ms if _tech_bucket(r)]
        hz = [r.spec.refresh_hz for r in ms if r.spec.refresh_hz]
        sdr = [r.spec.sdr_nits for r in ms if r.spec.sdr_nits]
        usd = [x for x in (rec_price_usd(r) for r in ms) if x]
        rows.append({"series": name, "n": len(ms),
                     "sizes": "、".join(f"{s:g}" for s in sizes),
                     "oled": round(100 * sum(1 for r in tech if _tech_bucket(r) == "OLED") / len(tech)) if tech else None,
                     "tech_n": len(tech),
                     "hz": f"{min(hz):g}–{max(hz):g}" if hz and min(hz) != max(hz) else (f"{hz[0]:g}" if hz else ""),
                     "sdr": round(median(sdr)) if sdr else None, "sdr_n": len(sdr),
                     "usd": round(median(usd)) if usd else None, "usd_n": len(usd),
                     "examples": [{"k": r.key, "name": f"{r.spec.brand} {r.spec.model}"} for r in sorted(ms, key=lambda r: r.spec.model or "")[:3]]})
    rows.sort(key=lambda x: (-x["n"], x["series"].lower()))
    return {"brand": brand, "rows": rows, "n": len(models), "only_one": len(rows) == 1,
            "unknown": len(models) - sum(r["n"] for r in rows)}
