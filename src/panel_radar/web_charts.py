"""NAS 網頁版分析頁、首頁儀表板的圖表（SVG，伺服器算好座標，瀏覽器只畫）。

從 web.py 搬出來（12-29 瘦身）：內容和行為沒變，web.py 仍然 import 這裡全部的名稱，web.chart_scatter 這類寫法照舊可用。
"""
from __future__ import annotations

from urllib.parse import quote


CH_W, CH_H, CH_PAD = 640, 320, 44
# DI-UI-01/02：手機另畫一張（寬 360、刻度減半、座標字 14px），390 寬手機上座標字實際約 14px，不是 640 縮小後的 6px
CHM_W, CHM_H, CHM_PAD = 360, 280, 44


def _is_oled(t: str) -> bool:
    return "OLED" in (t or "").upper()


def chart_scatter(rows: list[dict], w: int = CH_W, h: int = CH_H, pad: int = CH_PAD, sparse: bool = False) -> dict:
    """SDR 亮度 × DCI-P3 散佈圖：每款一點，OLED／LCD 分色；只畫兩個值都有、而且在合理範圍內的。
    sparse＝手機版：刻度減半（x 每 400／800、y 每 20）。"""
    pts = [r for r in rows if r.get("sdr") and r.get("p3") and 100 <= r["sdr"] <= 2000 and 30 <= r["p3"] <= 110]
    if len(pts) < 5:
        return {"n": len(pts), "pts": []}
    x0, x1 = 200, max(800, max(r["sdr"] for r in pts))
    y0, y1 = min(40, min(r["p3"] for r in pts)), 105
    sx = lambda v: pad + (min(max(v, x0), x1) - x0) / (x1 - x0) * (w - pad * 1.5)
    sy = lambda v: h - pad - (min(max(v, y0), y1) - y0) / (y1 - y0) * (h - pad * 1.5)
    out = [{"x": f"{sx(r['sdr']):.1f}", "y": f"{sy(r['p3']):.1f}", "c": "oled" if _is_oled(r["t"]) else "lcd",
            "title": f"{r['b']} {r['m']}：SDR {r['sdr']:g} nits、DCI-P3 {r['p3']:g}%", "k": r["k"]} for r in pts]
    k = 2 if sparse else 1
    xt = [{"v": v, "x": f"{sx(v):.1f}"} for v in range(x0, int(x1) + 1, (200 if x1 <= 1200 else 400) * k)]
    yt = [{"v": v, "y": f"{sy(v):.1f}"} for v in range(int(y0 // 10 * 10 + 10), 101, 10 * k)]
    return {"n": len(pts), "pts": out, "xt": xt, "yt": yt, "oled": sum(p["c"] == "oled" for p in out),
            "lcd": sum(p["c"] == "lcd" for p in out), "note": scatter_note(pts),
            "table": [{"k": r["k"], "name": f"{r['b']} {r['m']}".strip(), "tech": "OLED" if _is_oled(r["t"]) else "LCD",
                       "sdr": r["sdr"], "p3": r["p3"]} for r in sorted(pts, key=lambda r: (-r["sdr"], -r["p3"]))]}


def chart_makers(rows: list[dict], top: int = 10, w: int = CH_W, mobile: bool = False) -> dict:
    """面板廠占比：已知面板廠的機型數，前 top 家，OLED／LCD 疊在一條。
    mobile＝手機版：條比較粗、列距大、右邊留給 14px 的「款數（占比）」；面板廠名太長就截短（完整名在 title）。"""
    cnt: dict[str, list[int]] = {}
    for r in rows:
        if r.get("mk"):
            c = cnt.setdefault(r["mk"], [0, 0])
            c[0 if _is_oled(r["t"]) else 1] += 1
    items = sorted(cnt.items(), key=lambda kv: -sum(kv[1]))[:top]
    total = sum(sum(v) for v in cnt.values())
    if not items:
        return {"bars": [], "total": 0}
    mx = max(sum(v) for _, v in items)
    width = w - (210 if mobile else 170)
    step, bh = (32, 20) if mobile else (26, 16)
    bars = []
    for i, (mk, (o, l)) in enumerate(items):
        wo, wl = o / mx * width, l / mx * width
        y = 8 + i * step
        bars.append({"mk": mk, "y": y, "wo": f"{wo:.1f}", "wl": f"{wl:.1f}", "xl": f"{130 + wo:.1f}",
                     "xt": f"{136 + wo + wl:.1f}", "n": o + l, "o": o, "l": l, "pct": f"{(o + l) / total:.0%}",
                     "ml": (mk[:13] + "…") if mobile and len(mk) > 14 else mk,
                     "ty1": y + (15 if mobile else 11), "ty2": y + (15 if mobile else 12)})
    top3 = sum(b["n"] for b in bars[:3])
    lead = bars[0]
    oled_share = f"{lead['o'] / lead['n']:.0%}" if lead["n"] else "0%"
    note = (f"{lead['mk']} 最多（{lead['n']} 款，占 {lead['pct']}，其中 OLED {oled_share}）"
            + (f"；前 3 家合計占 {top3 / total:.0%}" if len(bars) >= 3 else "") + "。")
    rows_t = [{"mk": b["mk"], "n": b["n"], "o": b["o"], "l": b["l"], "pct": b["pct"]} for b in bars]
    return {"bars": bars, "total": total, "h": 16 + len(bars) * step, "bh": bh, "w": w, "note": note, "table": rows_t}


# ── Wave 7B（12／33／I41）：CIE 色域圖、分布長條圖、點圖看機型清單 ─────────────
# CIE 1931 2° 光譜軌跡（x, y），380～700 nm；畫成馬蹄形外框，最後一段直線是紫線。
CIE_LOCUS = [(0.1741, 0.0050), (0.1733, 0.0048), (0.1714, 0.0051), (0.1644, 0.0109), (0.1566, 0.0177), (0.1440, 0.0297),
             (0.1241, 0.0578), (0.1096, 0.0868), (0.0913, 0.1327), (0.0687, 0.2007), (0.0454, 0.2950), (0.0235, 0.4127),
             (0.0082, 0.5384), (0.0039, 0.6548), (0.0139, 0.7502), (0.0389, 0.8120), (0.0743, 0.8338), (0.1142, 0.8262),
             (0.1547, 0.8059), (0.2296, 0.7543), (0.3016, 0.6923), (0.3731, 0.6245), (0.4441, 0.5547), (0.5125, 0.4866),
             (0.5752, 0.4242), (0.6270, 0.3725), (0.6658, 0.3340), (0.6915, 0.3083), (0.7190, 0.2809), (0.7300, 0.2700),
             (0.7347, 0.2653)]
# 三個常用色域的紅綠藍原色（x, y）與 D65 白點
CIE_GAMUTS = [("srgb", "sRGB", ((0.64, 0.33), (0.30, 0.60), (0.15, 0.06))),
              ("p3", "DCI-P3", ((0.680, 0.320), (0.265, 0.690), (0.150, 0.060))),
              ("bt2020", "Rec.2020", ((0.708, 0.292), (0.170, 0.797), (0.131, 0.046)))]
CIE_D65 = (0.3127, 0.3290)
# 依文章寫的 DCI-P3 覆蓋率分三組（沒有色座標，只是估計所在範圍）；sRGB 約等於 DCI-P3 的 74%
CIE_GROUPS = [("hi", "DCI-P3 約滿（≥95%）", 95, 999), ("mid", "介於 sRGB 與 DCI-P3（75～94%）", 75, 95),
              ("lo", "約 sRGB 或更窄（<75%）", 0, 75)]
DRILL_MAX = 40  # 點圖後列出的機型最多幾款，其餘到查找頁看
CIE_W, CIE_H, CIE_PAD = 440, 460, 40
CIEM_W, CIEM_H, CIEM_PAD = 340, 360, 34


def _drill(rows: list[dict], val=None) -> dict:
    """點圖後看到的機型清單：依 val（預設 SDR 亮度）由高到低，最多 DRILL_MAX 款。"""
    key = val or (lambda r: -(r.get("sdr") or 0))
    items = [{"k": r["k"], "name": f"{r.get('b', '')} {r.get('m', '')}".strip() or "（無機型名）",
              "t": r.get("t") or "", "sz": r.get("sz"), "p3": r.get("p3"), "hz": r.get("hz")} for r in sorted(rows, key=key)]
    return {"n": len(items), "list": items[:DRILL_MAX], "more": max(len(items) - DRILL_MAX, 0)}


def chart_cie(rows: list[dict], w: int = CIE_W, h: int = CIE_H, pad: int = CIE_PAD) -> dict:
    """CIE 1931 色度圖（12）：光譜軌跡＋sRGB／DCI-P3／Rec.2020 三角形，旁邊依 DCI-P3 覆蓋率分組計數；點組別看機型（I41）。"""
    sx = lambda x: pad + x / 0.8 * (w - pad * 1.5)
    sy = lambda y: h - pad - y / 0.9 * (h - pad * 1.5)
    pts = lambda seq: " ".join(f"{sx(x):.1f},{sy(y):.1f}" for x, y in seq)
    have = [r for r in rows if r.get("p3") and 30 <= r["p3"] <= 110]
    groups = []
    for gid, label, lo, hi in CIE_GROUPS:
        rs = [r for r in have if lo <= r["p3"] < hi]
        d = _drill(rs, lambda r: (-(r.get("p3") or 0), -(r.get("sdr") or 0)))
        groups.append({"id": gid, "label": label, "n": len(rs), "pct": f"{len(rs) / len(have):.0%}" if have else "0%", "drill": d})
    ticks_x = [{"v": f"{v / 10:.1f}", "x": f"{sx(v / 10):.1f}"} for v in range(0, 9, 2)]
    ticks_y = [{"v": f"{v / 10:.1f}", "y": f"{sy(v / 10):.1f}"} for v in range(0, 10, 2)]
    tri = [{"id": gid, "name": name, "pts": pts(p), "lx": f"{sx(p[1][0]):.1f}", "ly": f"{sy(p[1][1]) - 6:.1f}"} for gid, name, p in CIE_GAMUTS]
    lead = max(groups, key=lambda g: g["n"]) if have else None
    note = (f"{len(have)} 款有 DCI-P3 覆蓋率；最多的是「{lead['label']}」{lead['n']} 款（{lead['pct']}）。" if lead and lead["n"] else "")
    return {"w": w, "h": h, "locus": pts(CIE_LOCUS + CIE_LOCUS[:1]), "tri": tri, "groups": groups, "n": len(have),
            "wx": f"{sx(CIE_D65[0]):.1f}", "wy": f"{sy(CIE_D65[1]):.1f}", "xt": ticks_x, "yt": ticks_y,
            "x0": f"{sx(0):.1f}", "x1": f"{sx(0.8):.1f}", "y0": f"{sy(0):.1f}", "y1": f"{sy(0.9):.1f}", "note": note}


def chart_bars(items: list[dict], w: int = CH_W, mobile: bool = False) -> dict:
    """通用橫條圖（33）：items 每項 label、n、href（到查找頁，條件和查找頁完全一樣）或 drill（頁內機型清單）。
    mobile＝手機版：條較粗、列距大、名稱太長截短（完整名在 title）。"""
    items = [i for i in items if i.get("n")]
    if not items:
        return {"bars": [], "total": 0}
    total = sum(i["n"] for i in items)
    mx = max(i["n"] for i in items)
    lw = 110 if mobile else 130
    width = w - lw - (80 if mobile else 90)
    step, bh = (32, 20) if mobile else (26, 16)
    bars = []
    for n_, i in enumerate(items):
        y = 8 + n_ * step
        bw = i["n"] / mx * width
        lab = i["label"]
        bars.append({"label": lab, "ml": (lab[:9] + "…") if mobile and len(lab) > 10 else lab, "n": i["n"],
                     "pct": f"{i['n'] / total:.0%}", "y": y, "w": f"{max(bw, 1):.1f}", "x": lw, "lx": lw - 6,
                     "xt": f"{lw + bw + 6:.1f}", "ty": y + (15 if mobile else 12), "href": i.get("href") or "",
                     "did": i.get("did") or "", "drill": i.get("drill")})
    return {"bars": bars, "total": total, "h": 16 + len(bars) * step, "bh": bh, "w": w}


SIZE_BUCKETS = [("13.9 吋以下", None, 13.9), ("14～14.9 吋", 14, 14.9), ("15～15.9 吋", 15, 15.9),
                ("16～16.9 吋", 16, 16.9), ("17 吋以上", 17, None)]


def _q(**kw) -> str:
    return "/search?" + "&".join(f"{k}={quote(str(v))}" for k, v in kw.items() if v not in (None, ""))


def dist_items(rows: list[dict], dim: str) -> list[dict]:
    """分布圖的資料（33、I41）。tech／brand／size 的 href 用查找頁的 ft／fb／fs1+fs2 條件，結果和長條上的款數一樣；
    refresh 查找頁只有「以上」條件，所以改成頁內機型清單（drill）。"""
    if dim in ("tech", "brand"):
        key, param = ("t", "ft") if dim == "tech" else ("b", "fb")
        cnt: dict[str, int] = {}
        for r in rows:
            if r.get(key):
                cnt[r[key]] = cnt.get(r[key], 0) + 1
        top = sorted(cnt.items(), key=lambda kv: (-kv[1], kv[0]))[:8 if dim == "tech" else 10]
        return [{"label": v, "n": n, "href": _q(**{param: v})} for v, n in top]
    if dim == "size":
        out = []
        for label, lo, hi in SIZE_BUCKETS:
            n = sum(1 for r in rows if r.get("sz") and (lo is None or r["sz"] >= lo) and (hi is None or r["sz"] <= hi))
            out.append({"label": label, "n": n, "href": _q(fs1=lo, fs2=hi)})
        return out
    if dim == "refresh":
        by: dict[int, list[dict]] = {}
        for r in rows:
            if r.get("hz"):
                by.setdefault(int(r["hz"]), []).append(r)
        top = sorted(sorted(by.items(), key=lambda kv: -len(kv[1]))[:8])
        return [{"label": f"{hz} Hz", "n": len(rs), "did": f"hz-{hz}", "drill": _drill(rs)} for hz, rs in top]
    raise ValueError(dim)


def maker_links(mkc: dict) -> dict:
    """面板廠占比圖每條加上查找頁連結（fm＝面板廠，完全相同）。"""
    for b in mkc.get("bars") or []:
        b["href"] = _q(fm=b["mk"])
    return mkc


DASH_CHARTS = [("scatter", "亮度 × 色域"), ("makers", "面板廠占比"), ("cie", "CIE 色域圖"), ("tech", "面板技術分布"),
               ("size", "尺寸分布"), ("refresh", "刷新率分布"), ("brand", "品牌分布"), ("oled", "OLED 滲透率")]


def analysis_charts(rows: list[dict]) -> dict:
    """分析頁 Wave 7B 新圖：桌機一張、手機另一張（DI-UI-01／02 同樣分開畫）。"""
    out = {"cie": chart_cie(rows), "ciem": chart_cie(rows, CIEM_W, CIEM_H, CIEM_PAD), "dash": DASH_CHARTS}
    for dim in ("tech", "size", "refresh", "brand"):
        it = dist_items(rows, dim)
        out[dim] = chart_bars(it)
        out[dim + "m"] = chart_bars(it, CHM_W, mobile=True)
    return out


def _median(vals: list[float]):
    v = sorted(vals)
    if not v:
        return None
    m = len(v) // 2
    return v[m] if len(v) % 2 else (v[m - 1] + v[m]) / 2


def scatter_note(pts_rows: list[dict]) -> str:
    """散佈圖的一句結論（I40）：OLED、LCD 各自的 SDR 亮度與 DCI-P3 中位數。"""
    parts = []
    for name, rs in (("OLED", [r for r in pts_rows if _is_oled(r["t"])]), ("LCD", [r for r in pts_rows if not _is_oled(r["t"])])):
        if rs:
            parts.append(f"{name} {len(rs)} 款：SDR 中位數 {_median([r['sdr'] for r in rs]):g} nits、"
                         f"DCI-P3 中位數 {_median([r['p3'] for r in rs]):g}%")
    return "；".join(parts) + "。" if parts else ""


ISSUE_CHART_MAX = 26  # 每期新機數圖最多畫最近 26 期（半年）


def chart_issue_counts(issues: list[dict], limit: int = ISSUE_CHART_MAX, w: int = CH_W, h: int = CH_H, pad: int = CH_PAD,
                       labels: int = 4) -> dict:
    """每期新機數圖（174）：最近 limit 期的新機款數，舊到新由左到右；附一句結論（I40）與表格（I35）。
    labels＝日期刻度大約幾段；手機版傳 2（刻度減半）。"""
    rows = [{"date": i["date"], "n": int((i.get("counts") or {}).get("new", 0) or 0),
             "u": int((i.get("counts") or {}).get("updated", 0) or 0), "sent": i.get("sent_new")} for i in issues[:limit]][::-1]
    if len(rows) < 2:
        return {"bars": [], "rows": rows, "note": ""}
    mx = max(max(r["n"] for r in rows), 1)
    plot_h = h - pad * 1.5
    step = (w - pad * 1.5) / len(rows)
    bw = max(step * 0.7, 2)
    bars = []
    for i, r in enumerate(rows):
        bh = r["n"] / mx * plot_h
        gap = max(len(rows) // labels, 1)
        bars.append({"date": r["date"], "n": r["n"], "x": f"{pad + i * step + (step - bw) / 2:.1f}",
                     "y": f"{h - pad - bh:.1f}", "w": f"{bw:.1f}", "h": f"{bh:.1f}",
                     "label": i == len(rows) - 1 or (i % gap == 0 and len(rows) - 1 - i >= gap / 2),
                     "lx": f"{pad + i * step + step / 2:.1f}"})
    avg = sum(r["n"] for r in rows) / len(rows)
    last = rows[-1]
    best = max(rows, key=lambda r: r["n"])
    if last["n"] > avg * 1.2:
        cmp = "高於"
    elif last["n"] < avg * 0.8:
        cmp = "低於"
    else:
        cmp = "接近"
    note = (f"最近一期（{last['date']}）新機 {last['n']} 款，{cmp}這 {len(rows)} 期平均 {avg:.1f} 款；"
            f"最多的是 {best['date']}（{best['n']} 款）。")
    return {"bars": bars, "rows": rows[::-1], "note": note, "max": mx, "base_y": h - pad,
            "yt": [{"v": v, "y": f"{h - pad - v / mx * plot_h:.1f}"} for v in sorted({0, mx // 2, mx})]}
