"""12-29 瘦身第 1 支（內部）：刪死碼、合併重複的寫法、把分析圖表拆到 web_charts.py。行為不變。
只用虛構資料。"""
import ast
import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

from display_intel import innovation, jsonstore, submission, web, web_charts, xlsx_safe

SRC = Path(web.__file__).parent
APP_JS = SRC / "web_static" / "app.js"


def test_jsonstore_keeps_latest_backups_and_600(tmp_path):
    path, bk = tmp_path / "x.json", tmp_path / "x-backup"
    for i in range(5):
        jsonstore.write_with_backups(path, bk, "x", {"version": 1, "n": i}, keep=3)
    assert '"n": 4' in path.read_text(encoding="utf-8")
    files = sorted(bk.glob("x-*.json"))
    assert len(files) == 3 and '"n": 3' in files[-1].read_text(encoding="utf-8")
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600 and stat.S_IMODE(os.stat(bk).st_mode) == 0o700
    assert not (tmp_path / "x.json.tmp").exists()


def test_stores_use_shared_writer(tmp_path):
    inno = innovation.Store(tmp_path)
    c = inno.save({"title": "虛構卡片"})
    inno.save({"id": c["id"], "title": "虛構卡片 2"})
    assert len(list((tmp_path).rglob("innovations-*.json"))) == 1
    assert "def _write" in Path(innovation.__file__).read_text(encoding="utf-8")
    for mod in (innovation, submission):
        src = Path(mod.__file__).read_text(encoding="utf-8")
        assert "write_with_backups(" in src and "os.replace(" not in src.split('"""', 2)[2]


@pytest.mark.parametrize("v", ["=1+1", "+886", "-3", "@SUM(A1)", "\tx", "\rx", "OLED", "", "3K"])
def test_csv_cells_same_rule_everywhere(v):
    want = "'" + v if v[:1] in ("=", "+", "-", "@", "\t", "\r") else v
    assert innovation._cell(v) == want and submission._cell(v) == want and xlsx_safe.excel_safe(v) == want
    assert submission._cell(None) == "" and submission._cell(["a", "=b"]) == "a、=b"


def test_now_iso_one_copy():
    assert innovation.now_iso is jsonstore.now_iso and submission.now_iso is jsonstore.now_iso
    assert len(jsonstore.now_iso()) == 25 and jsonstore.now_iso().endswith("+00:00")


def test_web_charts_split_keeps_names():
    for name in ("chart_scatter", "chart_makers", "chart_cie", "chart_bars", "chart_issue_counts", "analysis_charts",
                 "dist_items", "maker_links", "scatter_note", "CHM_W", "DASH_CHARTS"):
        assert getattr(web, name) is getattr(web_charts, name)
    tree = ast.parse((SRC / "web_charts.py").read_text(encoding="utf-8"))
    mods = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    assert "web" not in mods and not any(m and m.endswith(".web") for m in mods)  # 不反過來依賴 web.py


def test_dead_code_gone():
    from display_intel import analytics, ihv, report
    assert not hasattr(report, "SPEC_COLS") and not hasattr(ihv, "badge_line")
    assert not hasattr(analytics, "trend_models") and not hasattr(innovation, "FIELDS")
    from display_intel import analytics as a
    assert a._low is ihv._low and a._low(["OLED", 2]) == "oled 2" and a._low(None) == ""


def test_app_js_one_post_helper():
    js = APP_JS.read_text(encoding="utf-8")
    assert js.count("function post(url,body)") == 1 and js.count("function $(s,r)") == 1
    assert js.startswith("// 共用小工具") and js.count("var post=DI.post") == 2


@pytest.mark.skipif(not shutil.which("node"), reason="沒有 node")
def test_app_js_loads_on_empty_page():
    harness = ("const el=()=>null;const st={};global.window=global;"
               "global.document={querySelector:el,querySelectorAll:()=>[],getElementById:el,addEventListener(){},"
               "body:{classList:{add(){},remove(){},toggle(){},contains(){return false}},dataset:{}},"
               "documentElement:{classList:{add(){},remove(){},toggle(){}},dataset:{}},createElement:()=>({setAttribute(){},appendChild(){},classList:{add(){}},style:{}})};"
               "global.localStorage={getItem:k=>st[k]||null,setItem:(k,v)=>{st[k]=String(v)},removeItem:k=>{delete st[k]}};"
               "global.sessionStorage=global.localStorage;global.location={hash:'',pathname:'/',search:'',href:'http://x/'};"
               "global.performance={getEntriesByType:()=>[]};global.history={replaceState(){}};"
               "global.matchMedia=()=>({matches:false,addEventListener(){}});global.addEventListener=()=>{};"
               "global.requestAnimationFrame=()=>0;global.navigator={};"
               "eval(require('fs').readFileSync(process.argv[1],'utf8'));console.log(typeof DI.post)")
    out = subprocess.run(["node", "-e", harness, str(APP_JS)], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0 and out.stdout.strip() == "function", out.stderr
