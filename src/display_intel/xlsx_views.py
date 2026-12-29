"""週報 Excel 的「本週摘要」與「交叉分析」工作表（11/30 使用者回饋：本週新增與更新要一目了然、趨勢要能交叉看）。

全部由程式計算，不經 AI。
"""

from __future__ import annotations

from openpyxl.formatting.rule import ColorScaleRule, DataBarRule
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from .xlsx_safe import excel_safe as _excel_safe, safe_href

NAVY = "1F3A5F"
GRAY = "7F7F7F"
THIN = Side(style="thin", color="D9D9D9")
WRAP = Alignment(vertical="center", wrap_text=True)
CENTER = Alignment(horizontal="center", vertical="center", wrap_text=True)

# 摘要卡片：(標題, ctx 欄位, 底色, 字色)
TILES = [
    ("新機", "new_panels", "E2F0D9", "375623"),
    ("規格更新", "updates", "FFF2CC", "7F6000"),
    ("傳聞證實", "confirmed", "DDEBF7", "1F4E79"),
    ("傳聞", "rumor_panels", "EDE7F6", "5B2C83"),
    ("平台／產線", None, "EDEDED", "404040"),
]


def _fmt(v) -> str:
    if v is None or v == "" or v == []:
        return ""
    if isinstance(v, float):
        return f"{v:g}"
    if isinstance(v, list):
        return "、".join(map(str, v))
    return str(v)


def _title(ws, row: int, text: str, ncols: int, fill: str = NAVY, size: int = 12):
    c = ws.cell(row=row, column=1, value=_excel_safe(text))
    c.font = Font(bold=True, size=size, color="FFFFFF")
    for j in range(1, ncols + 1):
        ws.cell(row=row, column=j).fill = PatternFill("solid", fgColor=fill)
    ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=ncols)
    ws.row_dimensions[row].height = 22


def _note(ws, row: int, text: str, ncols: int, italic: bool = True, color: str = GRAY):
    c = ws.cell(row=row, column=1, value=_excel_safe(text))
    c.font, c.alignment = Font(italic=italic, color=color), Alignment(wrap_text=True, vertical="top")
    ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=ncols)
    ws.row_dimensions[row].height = 30 if len(text) > 90 else 18


def _header(ws, row: int, names: list[str], fill: str = "D9E1F2"):
    for j, n in enumerate(names, 1):
        c = ws.cell(row=row, column=j, value=_excel_safe(n))
        c.font, c.fill, c.alignment = Font(bold=True), PatternFill("solid", fgColor=fill), CENTER
        c.border = Border(bottom=Side(style="medium", color="8EA9DB"))
    ws.row_dimensions[row].height = 30


def _link(cell, url: str, text: str):
    cell.value = _excel_safe(text or "來源")
    url = safe_href(url)  # DI-100：file://、UNC 不做成可點的連結
    if url:
        cell.hyperlink, cell.font = url, Font(color="0563C1", underline="single")


# ---------- 本週摘要 ----------

MODEL_COLS = [("品牌", 10), ("機型", 30), ("尺寸", 7), ("面板", 10), ("解析度", 12), ("刷新率", 8), ("SDR 亮度", 9),
              ("色域", 12), ("面板廠", 12), ("起價", 14), ("完整度", 9), ("可信度", 10), ("來源", 22)]


def _model_row(card: dict) -> list:
    s, rec = card["spec"], card["rec"]
    gamut = (f"P3 {s['dci_p3_pct']:g}%" if s.get("dci_p3_pct") else f"sRGB {s['srgb_pct']:g}%" if s.get("srgb_pct") else "")
    return [card["brand"], card["model"], _fmt(rec.size_corrected or s.get("size_inch")), s.get("panel_tech") or "",
            card.get("res") or "", f"{s['refresh_hz']:g}Hz" if s.get("refresh_hz") else "",
            f"{s['sdr_nits']:g}" if s.get("sdr_nits") else "", gamut,
            rec.maker or "", card.get("price") or "", card["score_pct"] / 100, card["confidence"]]


def _model_table(ws, row: int, cards: list[dict], stripe: str) -> int:
    _header(ws, row, [n for n, _ in MODEL_COLS])
    first = row + 1
    for i, card in enumerate(cards):
        row += 1
        for j, v in enumerate(_model_row(card), 1):
            c = ws.cell(row=row, column=j, value=_excel_safe(v))
            c.alignment, c.border = WRAP, Border(bottom=THIN)
            if i % 2:
                c.fill = PatternFill("solid", fgColor=stripe)
        ws.cell(row=row, column=2).font = Font(bold=True)
        ws.cell(row=row, column=11).number_format = "0%"
        _link(ws.cell(row=row, column=13), card.get("source_url"), card.get("source_name"))
    if cards:
        ws.conditional_formatting.add(f"K{first}:K{row}", DataBarRule(start_type="num", start_value=0, end_type="num",
                                                                       end_value=1, color="70AD47", showValue=True))
    return row


def write_summary_sheet(ws, ctx: dict):
    """本週摘要：上方數字卡片；新機一列一款（重點規格）；規格更新一列一個欄位（原本 → 現在）。"""
    period = ctx.get("period_label", "本週")
    ws.title = f"{period}摘要"
    ncols = len(MODEL_COLS)
    for j, (_, w) in enumerate(MODEL_COLS, 1):
        ws.column_dimensions[get_column_letter(j)].width = w
    _title(ws, 1, f"顯示器情報週報｜{period}摘要（{ctx.get('date', '')}）", ncols, size=14)
    _note(ws, 2, f"這一頁只列{period}有變化的機型。全部欄位在「{period}明細」，所有機型在「全部面板紀錄」，"
                 "規格比較在「比較表」。發現錯誤：填「人工更正」頁，直接回覆週報 email 附上這個檔案即可。", ncols)

    # 數字卡片：每張占 2 欄、2 列
    counts = {k: len(ctx.get(k) or []) for _, k, _, _ in TILES if k}
    other = len(ctx.get("platform") or []) + len(ctx.get("fabs") or [])
    n_changes = sum(len(c.get("changes_list") or []) for c in ctx.get("updates") or [])
    for i, (label, key, bg, fg) in enumerate(TILES):
        col = 1 + i * 2
        val = counts.get(key, other) if key else other
        sub = f"{label}（{n_changes} 項變更）" if key == "updates" and n_changes else label
        for r in (4, 5):
            for cc in (col, col + 1):
                ws.cell(row=r, column=cc).fill = PatternFill("solid", fgColor=bg)
        top = ws.cell(row=4, column=col, value=_excel_safe(val))
        top.font, top.alignment = Font(bold=True, size=22, color=fg), CENTER
        bottom = ws.cell(row=5, column=col, value=_excel_safe(sub))
        bottom.font, bottom.alignment = Font(bold=True, color=fg), CENTER
        ws.merge_cells(start_row=4, start_column=col, end_row=4, end_column=col + 1)
        ws.merge_cells(start_row=5, start_column=col, end_row=5, end_column=col + 1)
    ws.row_dimensions[4].height = 34

    row = 7
    new = ctx.get("new_panels") or []
    _title(ws, row, f"■ {period}新機（{len(new)} 款）", ncols, fill="548235")
    if new:
        row = _model_table(ws, row + 1, new, "F2F8EE")
    else:
        row += 1
        _note(ws, row, f"{period}沒有新機。", ncols)

    ups = ctx.get("updates") or []
    row += 2
    _title(ws, row, f"■ 規格更新（{len(ups)} 款、{n_changes} 項變更：原本 → 現在）", ncols, fill="BF8F00")
    row += 1
    _header(ws, row, ["品牌", "機型", "欄位", "", "原本", "", "→", "現在", "", "新出處", "", "可信度", "來源"])
    for a, b in ((3, 4), (5, 6), (8, 9), (10, 11)):
        ws.merge_cells(start_row=row, start_column=a, end_row=row, end_column=b)
    if not ups:
        row += 1
        _note(ws, row, f"{period}沒有規格更新。", ncols)
    for k, card in enumerate(ups):
        changes = card.get("changes_list") or [("（無欄位明細）", "", "", "")]
        for i, (label, old, new_v, src) in enumerate(changes):
            row += 1
            fill = PatternFill("solid", fgColor="FFFBEF" if k % 2 else "FFFFFF")
            vals = {1: card["brand"] if i == 0 else "", 2: card["model"] if i == 0 else "", 3: label,
                    5: old or "（原本沒有）", 7: "→", 8: new_v or "（清空）", 10: src,
                    12: card["confidence"] if i == 0 else ""}
            for j in range(1, ncols + 1):
                c = ws.cell(row=row, column=j, value=_excel_safe(vals.get(j)))
                c.fill, c.alignment = fill, WRAP
                c.border = Border(top=THIN) if i == 0 else Border()
            for a, b in ((3, 4), (5, 6), (8, 9), (10, 11)):
                ws.merge_cells(start_row=row, start_column=a, end_row=row, end_column=b)
            ws.cell(row=row, column=2).font = Font(bold=True)
            ws.cell(row=row, column=5).font = Font(color=GRAY, italic=not old, strike=bool(old))
            ws.cell(row=row, column=7).alignment = CENTER
            ws.cell(row=row, column=8).font = Font(bold=True, color="006100")
            if i == 0:
                _link(ws.cell(row=row, column=13), card.get("source_url"), card.get("source_name"))

    for key, label, fill, stripe in (("confirmed", "傳聞證實（之前是傳聞，這週有可靠來源證實）", "2E75B6", "EEF4FB"),
                                     ("rumor_panels", "傳聞（還沒有官方或評測證實）", "7030A0", "F5F0FA")):
        cards = ctx.get(key) or []
        if not cards:
            continue
        row += 2
        _title(ws, row, f"■ {label}（{len(cards)} 款）", ncols, fill=fill)
        row = _model_table(ws, row + 1, cards, stripe)

    row += 2
    _note(ws, row, "完整度＝13 項重點規格已知幾成。空白＝文章沒寫（不是不支援）。規格更新的「原本」劃線＝被更可信或更新的來源取代；"
                   "「原本沒有」＝這週補上的規格。", ncols)
    ws.freeze_panes = "A7"
    ws.sheet_view.showGridLines = False
    ws.page_setup.orientation = "landscape"
    ws.page_setup.fitToWidth, ws.page_setup.fitToHeight = 1, 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    return ws


# ---------- 交叉分析 ----------

def _bias_note(n: int) -> str:
    return (f"口徑：資料庫內可信度 C 以上的機型（{n} 款，每款取資料最完整的一個選配），每張表只計算兩項規格都有標示的機型。"
            "這是「被報導的機型」，不是出貨市佔：OLED、電競機比較常被報導，所以比例會偏高"
            "（例：Omdia 估 2027 年筆電 OLED 面板滲透率才接近 9%）。少於 5 款的列用灰字，只供參考。")


def _v_word(v) -> str:
    return "—" if v is None else "強" if v >= 0.4 else "中" if v >= 0.2 else "弱"


def write_cross_sheet(ws, ctx: dict):
    """交叉分析：全部分類兩兩交叉。最上面是關聯總覽（哪兩項規格關係最強）與最強 10 組的讀法，下面是每一組的占比表。"""
    tables = [t for t in ctx.get("cross") or [] if not t.get("insufficient")]
    assoc = ctx.get("assoc") or {"names": [], "cell": {}}
    names = assoc["names"]
    width = max(len(names) + 1, 2 + max([len(t["cols"]) for t in tables] + [5]))
    ws.column_dimensions["A"].width = 20
    for j in range(2, width + 2):
        ws.column_dimensions[get_column_letter(j)].width = 11
    _title(ws, 1, f"交叉分析：全部 {len(names)} 種分類兩兩交叉（共 {len(tables)} 組）", width, size=13)
    _note(ws, 2, _bias_note(ctx.get("cross_n") or 0), width)
    ws.row_dimensions[2].height = 46

    # 1. 關聯總覽
    row = 4
    _title(ws, row, "① 關聯總覽：數字越接近 1，兩項規格越常一起出現（偏誤修正的 Cramér's V；0.4 以上＝強、0.2–0.4＝中）", width, fill="2F5597", size=11)
    row += 1
    _header(ws, row, [""] + names)
    top = row + 1
    for a in names:
        row += 1
        ws.cell(row=row, column=1, value=_excel_safe(a)).font = Font(bold=True)
        for j, b in enumerate(names, 2):
            c = ws.cell(row=row, column=j)
            if a == b:
                c.fill = PatternFill("solid", fgColor="EDEDED")
                continue
            v = assoc["cell"].get((a, b))
            if v:
                c.value = _excel_safe(v[0])
                c.number_format = "0.00"
                c.alignment = CENTER
                if v[1] < 30:
                    c.font = Font(color=GRAY, italic=True)
    if names:
        ws.conditional_formatting.add(f"B{top}:{get_column_letter(len(names) + 1)}{row}",
                                      ColorScaleRule(start_type="num", start_value=0, start_color="FFFFFF", end_type="num",
                                                     end_value=0.6, end_color="2F5597"))
    row += 1
    _note(ws, row, "灰色斜體＝兩項都有標示的機型少於 30 款。「關係強」只代表常一起出現，不代表因果（例如品牌 × 處理器平台強，是因為 Apple 只用自家晶片）。", width)

    # 2. 最強 10 組
    row += 2
    _title(ws, row, "② 關係最強的 10 組（樣本 30 款以上）：一句話讀法", width, fill="2F5597", size=11)
    strong = [t for t in tables if t["base"] >= 30][:10]
    for k, t in enumerate(strong, 1):
        row += 1
        ws.cell(row=row, column=1, value=_excel_safe(f"{k}. {t['title']}")).font = Font(bold=True)
        ws.cell(row=row, column=2, value=_excel_safe(f"{t['v']:.2f}（{_v_word(t['v'])}）")).alignment = CENTER
        c = ws.cell(row=row, column=3, value=_excel_safe(t["finding"] or "—"))
        c.alignment = Alignment(wrap_text=True, vertical="center")
        ws.merge_cells(start_row=row, start_column=3, end_row=row, end_column=width)
        ws.row_dimensions[row].height = 30

    # 3. 每一組的占比表
    row += 2
    _title(ws, row, "③ 每一組的占比表（數字＝該列的占比 %；依關係由強到弱排，樣本少於 30 款的排在後面）", width, fill="2F5597", size=11)
    row += 2
    for t in tables:
        ncol = len(t["cols"]) + 2
        small_t = t["base"] < 30
        _title(ws, row, f"{t['rname']} × {t['cname']}（{t['base']} 款；關聯 {t['v']:.2f} {_v_word(t['v'])}）" if t.get("v") is not None
               else f"{t['rname']} × {t['cname']}（{t['base']} 款）", ncol, fill="8497B0" if small_t else "2F5597", size=11)
        row += 1
        if t["finding"]:
            c = ws.cell(row=row, column=1, value=_excel_safe("讀法：" + t["finding"]))
            c.font, c.alignment = Font(bold=True, color="1F3A5F"), Alignment(wrap_text=True, vertical="center")
            ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=max(ncol, 8))
            ws.row_dimensions[row].height = 32 if len(t["finding"]) > 40 else 18
            row += 1
        _header(ws, row, [t["rname"]] + [f"{c} %" for c in t["cols"]] + ["款數"])
        first = row + 1
        for r in t["rows"] + [{"name": "整體", "n": t["base"], "pct": t["overall"], "_all": True}]:
            row += 1
            small = r["n"] < 5
            nc = ws.cell(row=row, column=1, value=_excel_safe(r["name"]))
            nc.font = Font(bold=True, italic=r.get("_all", False), color=GRAY if small else "000000")
            for j, col in enumerate(t["cols"], 2):
                c = ws.cell(row=row, column=j, value=_excel_safe(r["pct"][col]))
                c.number_format, c.alignment = "0", CENTER
                if small or r.get("_all"):
                    c.font = Font(color=GRAY, italic=True)
                if r.get("_all"):
                    c.border = Border(top=Side(style="thin", color="8EA9DB"))
            n = ws.cell(row=row, column=ncol, value=_excel_safe(r["n"]))
            n.alignment, n.font = CENTER, Font(color=GRAY)
        if row - 1 >= first:
            ws.conditional_formatting.add(
                f"B{first}:{get_column_letter(ncol - 1)}{row - 1}",
                ColorScaleRule(start_type="num", start_value=0, start_color="FFFFFF", end_type="num", end_value=100, end_color="5B9BD5"))
        row += 2
    ws.freeze_panes = "B4"
    ws.sheet_view.showGridLines = False
    return ws


# ---------- 綜合比較 ----------

def write_profile_sheet(ws, ctx: dict):
    """綜合比較：每個分類的每個值一列，用同一組指標比較；每欄各自上色（深＝高）。第一列「全部新機」是比較基準。"""
    prof = ctx.get("profile") or {"cols": [], "rows": []}
    cols = prof["cols"]
    width = len(cols) + 3
    ws.column_dimensions["A"].width = 12
    ws.column_dimensions["B"].width = 18
    ws.column_dimensions["C"].width = 7
    for j in range(4, width + 1):
        ws.column_dimensions[get_column_letter(j)].width = 11
    _title(ws, 1, "綜合比較：每一種規格分類的整體輪廓（同一組指標並排比較）", width, size=13)
    _note(ws, 2, _bias_note(ctx.get("cross_n") or 0).replace("每張表只計算兩項規格都有標示的機型", "每個指標只計算有標示該規格的機型")
          + " 第一列「全部新機」是比較基準；每一欄各自上色，越深越高。", width)
    ws.row_dimensions[2].height = 46
    row = 4
    _header(ws, row, ["分類", "值", "款數"] + cols)
    first = row + 1
    last_dim = None
    prev_dim = None
    for r in prof["rows"]:
        row += 1
        small = r["n"] < 5
        is_all = r["dim"] == "全部"
        ws.cell(row=row, column=1, value=_excel_safe(r["dim"] if r["dim"] != last_dim else "")).font = Font(bold=True)
        last_dim = r["dim"]
        ws.cell(row=row, column=2, value=_excel_safe(r["name"])).font = Font(bold=not small, color=GRAY if small else "000000")
        ws.cell(row=row, column=3, value=_excel_safe(r["n"])).alignment = CENTER
        for j, col in enumerate(cols, 4):
            c = ws.cell(row=row, column=j, value=_excel_safe(r.get(col)))
            c.alignment = CENTER
            c.number_format = '"$"#,##0' if "價" in col else "0"
            if small or (r.get(col + "_n") is not None and r.get(col + "_n", 0) < 5):
                c.font = Font(color=GRAY, italic=True)
        top = Border(top=Side(style="thin", color="8EA9DB")) if r["dim"] != prev_dim else Border()
        prev_dim = r["dim"]
        for j in range(1, width + 1):
            ws.cell(row=row, column=j).border = top
            if is_all:
                ws.cell(row=row, column=j).fill = PatternFill("solid", fgColor="FFF2CC")
    for j, col in enumerate(cols, 4):
        if row < first + 1:
            break
        L = get_column_letter(j)
        end = "F4B183" if ("價" in col or "亮度" in col) else "5B9BD5"
        ws.conditional_formatting.add(f"{L}{first + 1}:{L}{row}",
                                      ColorScaleRule(start_type="min", start_color="FFFFFF", end_type="max", end_color=end))
    row += 1
    _note(ws, row, "灰色斜體＝這一列或這一格的樣本少於 5 款。空白＝這一組沒有機型標示該規格。百分比與中位數都只算有標示的機型，"
                   "所以同一列各欄的樣本數可能不同。", width)

    meds = [m for m in ctx.get("medians") or [] if m["price"] or m["sdr"]]
    if meds:
        row += 2
        _title(ws, row, "尺寸 × 面板技術：上市價與亮度中位數", 6, fill="2F5597", size=11)
        row += 1
        _header(ws, row, ["尺寸", "面板", "款數", "美元起價中位數", "（有標價款數）", "SDR 亮度中位數 nits"])
        for m in meds:
            row += 1
            small = m["n"] < 3
            vals = [m["size"], m["tech"], m["n"], m["price"], m["price_n"] or None,
                    f"{m['sdr']}（{m['sdr_n']} 款）" if m["sdr"] else None]
            for j, v in enumerate(vals, 1):
                c = ws.cell(row=row, column=j, value=_excel_safe(v))
                c.alignment = CENTER if j > 1 else WRAP
                if small:
                    c.font = Font(color=GRAY, italic=True)
            ws.cell(row=row, column=4).number_format = '"$"#,##0'
        row += 1
        _note(ws, row, "同尺寸 OLED 和 LCD 的價差，會混到顯示卡等其他規格的差異（例如 16 吋 LCD 多是有獨立顯卡的電競機），"
                       "不能全部當成面板的價差。", 6)
    ws.freeze_panes = "D5"
    ws.sheet_view.showGridLines = False
    return ws


# ---------- I29 並排比較匯出 ----------

CMP_BEST = "DEEDE4"   # 畫面 td.best 的 rgba(21,128,61,.14) 疊在白底上
CMP_DIFF = "FBEBDD"   # 值不一樣的列：欄位名稱格底色（同手機版 .mrow.diff 的橘色）
CMP_DIFF_FONT = "B45309"


def _cmp_cell(v):
    """數字照數字寫；文字一律經過 excel_safe（= + - @ Tab 換行開頭的加前引號）。"""
    if isinstance(v, bool):
        return _excel_safe("是" if v else "否")
    if isinstance(v, (int, float)):
        return v
    return _excel_safe("" if v is None else str(v))


def compare_workbook(cmp: dict, title: str = "並排比較") -> bytes:
    """把 web.compare_table 的結果寫成 .xlsx：第一欄欄位名稱，每款一欄，最後一欄「差異」。
    最好的數值綠底粗體（同畫面 td.best）；值不一樣的列，欄位名稱格橘底、差異欄寫「不同」。
    少於 2 款時只寫一行說明，不產生對照表。"""
    import io

    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "並排比較"
    recs, rows = cmp.get("recs") or [], cmp.get("rows") or []
    n = len(recs)
    if n < 2:
        ws.cell(row=1, column=1, value=_excel_safe("選的機型少於 2 款，沒有可以對照的內容。請先在比較頁選 2～4 款再匯出。"))
        ws.column_dimensions["A"].width = 60
    else:
        ncols = n + 2
        _title(ws, 1, title, ncols)
        _note(ws, 2, "綠底粗體＝這幾款裡最好的數值；欄位名稱橘底、最後一欄寫「不同」＝這幾款的值不一樣。數值以匯出當時的資料庫為準。", ncols)
        names = ["欄位"] + [" ".join(x for x in [r.spec.brand, r.spec.model] if x) or r.key for r in recs] + ["差異"]
        _header(ws, 3, names)
        best_fill, diff_fill = PatternFill("solid", fgColor=CMP_BEST), PatternFill("solid", fgColor=CMP_DIFF)
        for i, row in enumerate(rows, 4):
            lab = ws.cell(row=i, column=1, value=_excel_safe(row["label"]))
            lab.font, lab.alignment = Font(bold=True), WRAP
            for j, v in enumerate(row["vals"]):
                c = ws.cell(row=i, column=j + 2, value=_cmp_cell(v))
                c.alignment = WRAP
                c.border = Border(bottom=THIN)
                if j in row["best"]:
                    c.fill, c.font = best_fill, Font(bold=True)
            d = ws.cell(row=i, column=n + 2, value=_excel_safe("不同" if row["diff"] else ""))
            d.alignment = CENTER
            if row["diff"]:
                lab.fill = diff_fill
                d.font = Font(bold=True, color=CMP_DIFF_FONT)
        ws.column_dimensions["A"].width = 18
        for j in range(n):
            ws.column_dimensions[get_column_letter(j + 2)].width = 26
        ws.column_dimensions[get_column_letter(n + 2)].width = 8
        ws.freeze_panes = "B4"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
