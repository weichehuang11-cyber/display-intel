"""Wave 6B（I28、I29、I22、I44、193）：比較表備註、比較表匯出 Excel、我的查詢比兩期、兩期週報並排、來源權重。
只用虛構的合成資料，不讀 data/panel-radar.sqlite。前端邏輯用 node 直接跑 app.js 抽出的純函式。"""
from __future__ import annotations

import io
import json
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import jinja2
import pytest
from openpyxl import load_workbook

from panel_radar import web, xlsx_views

STATIC = Path(web.__file__).parent / "web_static"
APP_JS = STATIC / "app.js"
TPL = Path(web.__file__).parent / "templates" / "web"

needs_node = pytest.mark.skipif(not shutil.which("node"), reason="沒有 node")


def _pure(js: str) -> str:
    a = js[js.index("function resMatcher("):js.index("function el(tag,")]
    b = js[js.index("function savedMatch("):js.index("(function(){var nm=$('#newmodels')")]
    return a + "\n" + b


def run_node(body: str):
    js = APP_JS.read_text(encoding="utf-8")
    script = _pure(js) + "\nvar RM=resMatcher(" + json.dumps(web.RES_WORDS) + ");\n" + \
        "console.log(JSON.stringify((function(){" + body + "})()))"
    out = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


# ---------------------------------------------------------------- I28

def test_i28_compare_template_has_notes_row():
    html = (TPL / "compare.html").read_text(encoding="utf-8")
    assert 'id="cmpnotes" hidden' in html and "<tfoot" in html
    assert 'class="cmpnote"' in html and 'id="cmpnoteadd"' in html
    js = APP_JS.read_text(encoding="utf-8")
    # DI-113（12-29）：備註改存 NAS（機型筆記 op=cmp）；'di-cmp-notes' 只剩第一次開新版時搬上去
    assert "'di-cmp-notes'" in js and "op:'cmp'" in js and "localStorage.setItem(NK" not in js
    assert "nt.hidden=!notesAny(nv,nks)" in js  # 載入時全部空白就隱藏
    assert "if(!notesAny(nv,nks))nt.hidden=true" in js  # 清空後再隱藏


@needs_node
def test_i28_note_helpers():
    r = run_node("var o=noteSet({},'k1','好看');var o2=noteSet(o,'k1','   ');"
                 "return {o:o,o2:o2,any1:notesAny(o,['k1','k2']),any2:notesAny(o2,['k1','k2']),other:notesAny(o,['k9'])}")
    assert r["o"] == {"k1": "好看"} and r["o2"] == {}
    assert r["any1"] is True and r["any2"] is False and r["other"] is False


# ---------------------------------------------------------------- I29

def _cmp(names):
    recs = [SimpleNamespace(key=f"B|{n}", spec=SimpleNamespace(brand="B", model=n)) for n in names]
    rows = [
        {"f": "sdr_nits", "label": "SDR 亮度", "vals": [500, 400], "diff": True, "best": {0}},
        {"f": "panel_tech", "label": "面板", "vals": ["OLED", "OLED"], "diff": False, "best": set()},
        {"f": "x1", "label": "備註A", "vals": ["=1+2", "+cmd"], "diff": True, "best": set()},
        {"f": "x2", "label": "@危險", "vals": ["-3", "@SUM(A1)"], "diff": True, "best": set()},
    ]
    return {"recs": recs, "rows": rows, "missing": [], "sel": [r.key for r in recs], "series": None}


def test_i29_xlsx_colors_and_formula_guard():
    data = xlsx_views.compare_workbook(_cmp(["Alpha", "=Beta"]))
    ws = load_workbook(io.BytesIO(data)).active
    assert ws.cell(row=3, column=2).value == "B Alpha"
    assert ws.cell(row=3, column=3).value == "B =Beta"
    assert ws.cell(row=3, column=4).value == "差異"
    best = ws.cell(row=4, column=2)
    assert best.value == 500 and best.font.bold and best.fill.fgColor.rgb.endswith(xlsx_views.CMP_BEST)
    assert not (ws.cell(row=4, column=3).fill.fgColor.rgb or "").endswith(xlsx_views.CMP_BEST)
    # 不同列：欄位名稱格橘底、差異欄「不同」；相同列沒有
    assert ws.cell(row=4, column=1).fill.fgColor.rgb.endswith(xlsx_views.CMP_DIFF) and ws.cell(row=4, column=4).value == "不同"
    assert not ws.cell(row=5, column=4).value
    assert not (ws.cell(row=5, column=1).fill.fgColor.rgb or "").endswith(xlsx_views.CMP_DIFF)
    # 公式注入
    assert ws.cell(row=6, column=2).value == "'=1+2" and ws.cell(row=6, column=3).value == "'+cmd"
    assert ws.cell(row=7, column=1).value == "'@危險"
    assert ws.cell(row=7, column=2).value == "'-3" and ws.cell(row=7, column=3).value == "'@SUM(A1)"
    assert all(c.data_type != "f" for row in ws.iter_rows() for c in row)


def test_i29_xlsx_under_two_models():
    ws = load_workbook(io.BytesIO(xlsx_views.compare_workbook({"recs": [], "rows": []}))).active
    assert "少於 2 款" in ws.cell(row=1, column=1).value and ws.max_row == 1


def test_i29_compare_template_has_export_link():
    html = (TPL / "compare.html").read_text(encoding="utf-8")
    assert 'href="/compare.xlsx?' in html
    assert 'path == "/compare.xlsx"' in (Path(web.__file__)).read_text(encoding="utf-8")


# ---------------------------------------------------------------- I22／I44 合成週報

def _card(key, brand, model, **kw):
    c = {"key": key, "brand": brand, "model": model, "screen": "", "bright": "", "gamut": "", "panel": "", "touch": "",
         "price": "", "derived": "", "changes": "", "confidence": "B", "source_name": "SiteA", "source_url": ""}
    c.update(kw)
    return c


def _issue(new=(), updated=(), fab=0):
    return {"sections": {"new": list(new), "updated": list(updated), "rumor_confirmed": [], "rumor": []},
            "platform": [], "fab": [{"maker": "F", "source_name": "S", "confidence": "B"}] * fab, "industry": [], "counts": {}}


def _snap(issues: dict):
    dates = sorted(issues, reverse=True)
    return SimpleNamespace(records={}, issues=[{"date": d, "counts": {}} for d in dates], issue_by_date=issues)


SNAP2 = _snap({
    "2026-12-20": _issue(new=[_card("Z|A1", "Z", "A1"), _card("Z|C3", "Z", "C3", bright="500 nits")], fab=1),
    "2026-12-13": _issue(new=[_card("Z|B2", "Z", "B2")], updated=[_card("Z|C3", "Z", "C3", bright="400 nits")]),
})


def test_i44_issue_pair_diff():
    p = web.issue_pair(SNAP2, "2026-12-13", "2026-12-20")  # 順序反過來也會把較新的放左邊
    assert p["a"] == "2026-12-20" and p["b"] == "2026-12-13" and not p["same"]
    assert p["only_a"] == 1 and p["only_b"] == 1 and p["changed"] == 1
    new = {s["key"]: s for s in p["sections"]}["new"]
    st_a = {c["name"]: c["st"] for c in new["a"]}
    assert st_a == {"Z A1": "only", "Z C3": "changed"}
    assert {c["name"]: c["st"] for c in new["b"]} == {"Z B2": "only"}
    assert [c for c in p["counts"] if c["label"] == "面板廠與世代線"][0] == {"label": "面板廠與世代線", "a": 1, "b": 0}


def test_i44_same_issue_and_unknown():
    p = web.issue_pair(SNAP2, "2026-12-20", "2026-12-20")
    assert p["same"] is True and p["sections"] == []
    assert web.issue_pair(SNAP2, "2026-12-20", "1999-01-01") is None
    env = jinja2.Environment(loader=jinja2.FileSystemLoader(str(TPL)))
    src = (TPL / "issues.html").read_text(encoding="utf-8")
    assert "選了同一期，請選兩期不同的週報" in src and 'name="a"' in src and 'name="b"' in src
    env.get_template("issues.html")  # 語法正確


def test_i22_issue_models_shape():
    im = web.issue_models(SNAP2)
    assert im["dates"] == ["2026-12-20", "2026-12-13"]
    assert im["keys"]["2026-12-20"] == ["Z|A1", "Z|C3"] and im["keys"]["2026-12-13"] == ["Z|B2", "Z|C3"]
    one = web.issue_models(_snap({"2026-12-20": _issue(new=[_card("Z|A1", "Z", "A1")])}))
    assert one["dates"] == ["2026-12-20"]
    assert "items" not in im and "items" not in im["keys"]


ROWS = [
    {"k": "Z|A1", "b": "Z", "m": "A1", "sz": 16, "t": "OLED", "r": "", "rw": 2880, "hz": 120, "sdr": 500, "mk": "", "x": "z a1 oled"},
    {"k": "Z|B2", "b": "Z", "m": "B2", "sz": 14, "t": "OLED", "r": "", "rw": 1920, "hz": 60, "sdr": 300, "mk": "", "x": "z b2 oled"},
    {"k": "Z|C3", "b": "Z", "m": "C3", "sz": 16, "t": "OLED", "r": "", "rw": 2560, "hz": 90, "sdr": 400, "mk": "", "x": "z c3 oled"},
    {"k": "Y|D4", "b": "Y", "m": "D4", "sz": 16, "t": "IPS", "r": "", "rw": 1920, "hz": 60, "sdr": 300, "mk": "", "x": "y d4 ips"},
]


@needs_node
def test_i22_issue_cmp_three_groups_and_single_issue():
    im = web.issue_models(SNAP2)
    one = web.issue_models(_snap({"2026-12-20": _issue(new=[_card("Z|A1", "Z", "A1")])}))
    r = run_node("var R=" + json.dumps(ROWS) + ",IM=" + json.dumps(im) + ",ONE=" + json.dumps(one) + ";"
                 "function ks(a){return a.map(function(x){return x.k})}"
                 "var x=issueCmp(R,IM,'?ft=OLED',RM),y=issueCmp(R,IM,'?fs1=15',RM),z=issueCmp(R,ONE,'?ft=OLED',RM),"
                 "e=issueCmp(R,{dates:[],keys:{}},'?q=z',RM);"
                 "return {x:[ks(x.add),ks(x.gone),ks(x.same)],y:[ks(y.add),ks(y.gone),ks(y.same)],z:[z.ok,z.msg],e:[e.ok,e.msg]}")
    assert r["x"] == [["Z|A1"], ["Z|B2"], ["Z|C3"]]
    assert r["y"] == [["Z|A1"], [], ["Z|C3"]]  # B2 是 14 吋，不符合 16 吋以上
    assert r["z"] == [False, "只有一期，無法比較"] and r["e"] == [False, "只有一期，無法比較"]


def test_i22_button_added_by_appjs_not_search_html():
    js = APP_JS.read_text(encoding="utf-8")
    assert "el('button','比兩期'" in js and "/api/issue-models" in js
    assert 'path == "/api/issue-models"' in Path(web.__file__).read_text(encoding="utf-8")


# ---------------------------------------------------------------- 193

@needs_node
def test_193_src_order():
    items = [{"s": "SiteA", "i": 0}, {"s": "SiteB", "i": 1}, {"s": "SiteC", "i": 2}, {"s": "SiteB", "i": 3}]
    r = run_node("var I=" + json.dumps(items) + ";function o(w){return srcOrder(I,w).map(function(x){return x.i})}"
                 "return {none:o({}),nul:o(null),bad:o({SiteA:'abc'}),w:o({SiteB:5,SiteC:2}),neg:o({SiteA:-1}),"
                 "top:srcTop({SiteB:5,SiteC:2}),top0:srcTop({})}")
    assert r["none"] == [0, 1, 2, 3] and r["nul"] == [0, 1, 2, 3] and r["bad"] == [0, 1, 2, 3]
    assert r["w"] == [1, 3, 2, 0]
    assert r["neg"] == [1, 2, 3, 0]
    assert r["top"] == 5 and r["top0"] is None


def test_193_issue_template_hooks():
    src = (TPL / "issue.html").read_text(encoding="utf-8")
    assert src.count('data-srcw=') == 4 and 'id="srcwlist"' in src and 'id="srcwclear"' in src
    js = APP_JS.read_text(encoding="utf-8")
    assert "'di-src-weights'" in js and "建議優先看" in js
    assert "if(Object.keys(w0).length)apply()" in js  # 沒設定權重時不動任何東西
