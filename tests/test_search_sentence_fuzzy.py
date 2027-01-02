"""Wave 6A（171、I30、I31、I33、I24）：一句話查詢、品牌／料號提示、料號容錯、欄寬調整。
只用虛構的合成資料，不讀 data/panel-radar.sqlite。前端邏輯用 node 直接跑 app.js 抽出的純函式。"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from panel_radar import web

STATIC = Path(web.__file__).parent / "web_static"
APP_JS = STATIC / "app.js"
SEARCH_HTML = Path(web.__file__).parent / "templates" / "web" / "search.html"

ROWS = [
    {"k": "k1", "b": "ZetaBrand", "m": "Alpha 16", "sz": 16.0, "t": "OLED", "r": "2880x1800", "rw": 2880, "hz": 120,
     "sdr": 500, "mk": "FabX", "pm": "ZX160-QK01", "x": "zetabrand alpha 16 oled fabx zx160-qk01"},
    {"k": "k2", "b": "Omicron", "m": "Beta 14", "sz": 14.0, "t": "IPS LCD", "r": "1920x1200", "rw": 1920, "hz": 60,
     "sdr": 300, "mk": "FabY", "pm": "OM140_AB22", "x": "omicron beta 14 ips lcd faby om140_ab22"},
    {"k": "k3", "b": "Kappa", "m": "Nova 16", "sz": 16.1, "t": "OLED", "r": "2560x1600", "rw": 2560, "hz": 90,
     "sdr": 400, "mk": "FabX", "pm": "KP161.ZZ09", "x": "kappa nova 16 oled fabx kp161.zz09"},
    {"k": "k4", "b": "Kappa", "m": "Nova 15", "sz": 15.6, "t": "OLED", "r": "2880x1620", "rw": 2880, "hz": 144,
     "sdr": 600, "mk": "FabZ", "pm": "", "x": "kappa nova 15 oled fabz"},
    {"k": "k5", "b": "Omicron", "m": "Gamma 16", "sz": 16.0, "t": "Mini-LED", "r": "2560x1600", "rw": 2560, "hz": 240,
     "sdr": 800, "mk": "FabY", "pm": "OM160MLX7", "x": "omicron gamma 16 mini-led faby om160mlx7"},
]


def _pure(js: str) -> str:
    return js[js.index("function resMatcher("):js.index("function el(tag,")]


def run_node(body: str):
    js = APP_JS.read_text(encoding="utf-8")
    script = _pure(js) + "\nvar RM=resMatcher(" + json.dumps(web.RES_WORDS) + ");var ROWS=" + json.dumps(ROWS) + \
        ";function find(q){var Q=qParse(q,RM);return ROWS.filter(function(r){return qMatch(r,Q,RM)}).map(function(r){return r.k})}\n" + \
        "console.log(JSON.stringify((function(){" + body + "})()))"
    out = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


needs_node = pytest.mark.skipif(not shutil.which("node"), reason="沒有 node")


@needs_node
def test_171_sentence_brightness():
    r = run_node("return {a:find('亮度 500 以上'),b:find('SDR 500以上'),c:find('刷新率 120 以下'),d:find('超過 120Hz'),"
                 "e:find('16吋以上'),f:find('亮度超過500'),p:qParse('亮度 500 以上',RM)}")
    assert r["a"] == ["k1", "k4", "k5"]
    assert r["b"] == ["k1", "k4", "k5"]
    assert r["c"] == ["k1", "k2", "k3"]
    assert r["d"] == ["k4", "k5"]
    assert r["e"] == ["k1", "k3", "k5"]
    assert r["f"] == ["k4", "k5"]
    assert r["p"]["conds"] == [{"f": "sdr", "op": "ge", "v": 500}] and r["p"]["words"] == []


@needs_node
def test_171_unparsed_falls_back_to_keywords():
    r = run_node("var q='kappa 這句看不懂';var Q=qParse(q,RM);"
                 "return {conds:Q.conds,words:Q.words,same:JSON.stringify(Q.words)===JSON.stringify(RM.n(q).split(/\\s+/).filter(Boolean)),"
                 "k:find('kappa nova'),oled:find('oled'),hz:find('120hz'),none:find('看不懂的句子')}")
    assert r["conds"] == [] and r["same"] is True
    assert r["k"] == ["k3", "k4"]
    assert r["oled"] == ["k1", "k3", "k4"]
    assert r["hz"] == ["k1"]  # 沒寫以上／以下：照舊當關鍵字
    assert r["none"] == []


@needs_node
def test_i30_size_tech_refresh_all_and():
    r = run_node("var Q=qParse('16 吋 OLED 120Hz以上',RM);return {Q:Q,a:find('16 吋 OLED 120Hz以上'),b:find('16吋 OLED'),"
                 "c:find(''),d:find('   '),e:find('16 吋 mini-led 刷新率 200 以上')}")
    assert r["Q"]["tech"] == ["oled"] and r["Q"]["words"] == []
    assert sorted(c["f"] for c in r["Q"]["conds"]) == ["hz", "sz"]
    assert r["a"] == ["k1"]  # k3 只有 90Hz、k4 是 15.6 吋、k5 不是 OLED
    assert r["b"] == ["k1", "k3"]  # 16.1 吋算 16 吋，15.6 不算
    assert r["c"] == ["k1", "k2", "k3", "k4", "k5"] and r["d"] == r["c"]  # 空白不篩
    assert r["e"] == ["k5"]


@needs_node
def test_i33_part_number_fuzzy():
    r = run_node("return {miss1:find('ZX160QK1'),sep:find('zx160_qk01'),sp:find('OM140 AB22'),dot:find('kp161-zz09'),"
                 "extra:find('OM160MLXX7'),wrong:find('ZX160-QK02'),far:find('ZX999-AB77'),short:find('zx16'),"
                 "shortTypo:find('alpa'),part:find('OM140-AB')}")
    assert r["miss1"] == ["k1"]  # 少一個字元
    assert r["sep"] == ["k1"] and r["sp"] == ["k2"] and r["dot"] == ["k3"]  # 分隔符號不同
    assert r["extra"] == ["k5"]  # 多一個字元
    assert r["wrong"] == ["k1"]  # 錯一個字元
    assert r["far"] == []  # 完全不符
    assert r["short"] == ["k1"]  # 原本片段比對照舊
    assert r["shortTypo"] == []  # 一般短字不會因為容錯亂中
    assert r["part"] == ["k2"]


@needs_node
def test_i31_suggestions():
    r = run_node("var L=sugList(ROWS);return {n:L.length,brands:L.filter(function(x){return x.s==='品牌'}).map(function(x){return x.v}),"
                 "om:sugHits(L,'om').map(function(x){return x.v}),pm:sugHits(L,'kp16').map(function(x){return x.v+'|'+x.s}),"
                 "none:sugHits(L,'qqqzz'),empty:sugHits(L,'')}")
    assert r["brands"] == ["ZetaBrand", "Omicron", "Kappa"]
    assert r["om"][:3] == ["Omicron", "OM140_AB22", "OM160MLX7"]
    assert r["pm"] == ["KP161.ZZ09|面板料號"]
    assert r["none"] == [] and r["empty"] == []
    js = APP_JS.read_text(encoding="utf-8")
    assert "$('#fqlist')" in js and "palData.brands" in js and "palData.pms" in js
    assert 'list="fqlist"' in SEARCH_HTML.read_text(encoding="utf-8") and '<datalist id="fqlist">' in SEARCH_HTML.read_text(encoding="utf-8")


def test_i31_palette_has_brands_and_part_numbers():
    class S:
        rows = [dict(r, sz=r["sz"], r=r["r"]) for r in ROWS] + [dict(ROWS[0], k="k9", b="zetabrand", pm="ZX160QK01 / NEW-PM9")]
        issues = [{"date": "2026-12-20"}]
    out = web.palette_items(S())
    assert "items" not in out
    assert out["brands"] == ["Kappa", "Omicron", "ZetaBrand"]  # 去重、不分大小寫
    assert out["pms"] == ["KP161.ZZ09", "NEW-PM9", "OM140_AB22", "OM160MLX7", "ZX160-QK01"]
    assert len(out["models"]) == 6 and out["issues"] == ["2026-12-20"]


def test_i24_column_width_code_and_controls():
    js = APP_JS.read_text(encoding="utf-8")
    html = SEARCH_HTML.read_text(encoding="utf-8")
    css = (STATIC / "app.css").read_text(encoding="utf-8")
    assert "localStorage.getItem('di-colw'" in js and "localStorage.setItem('di-colw'" in js and "localStorage.removeItem('di-colw')" in js
    assert "function colwApply(" in js and "colwApply();" in js and "'pointerdown'" in js and "'pointermove'" in js
    assert 'id="fcolw"' in html and "清除欄寬" in html
    assert "#ftable .colrs" in css and "col-resize" in css and "touch-action:none" in css
    # 沒破壞：虛擬捲動、排序點擊、選欄位仍在
    assert "function vrender(" in js and "th[data-s]" in js and "function colsApply(" in js and "'di-cols'" in js
    assert "hd.addEventListener('click',function(e){e.stopPropagation()})" in js  # 拖把手不觸發排序
