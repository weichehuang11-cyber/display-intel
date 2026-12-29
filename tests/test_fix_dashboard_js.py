"""DI-105（12-29）：分析頁「我的儀表板」的程式在 app.js 大區塊外面，卻直接用 $、$$、el、toast，
一打開分析頁就丟 ReferenceError，儀表板不能用，後面的程式（行動版分析區塊收合、自訂選單）也跟著停。"""

import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "src/display_intel/web_static/app.js"
RUN = ROOT / "tests/js/fake_dom_run.js"
ANALYSIS_IDS = ["toast", "mydash", "mydash-list", "mydash-empty", "mydash-guess", "navall", "navcfgbox"]


def test_dashboard_block_takes_helpers_from_di():
    js = APP.read_text(encoding="utf-8")
    block = js[js.index("var DASH7B="):]
    block = block[block.index("(function(){"):]
    head = block[:400]
    assert re.search(r"var \$=DI\.\$,\$\$=DI\.\$\$,el=DI\.el,toast=DI\.toast", head)
    assert "DI.el=el;DI.toast=toast;" in js


@pytest.mark.skipif(not shutil.which("node"), reason="沒有 node")
@pytest.mark.parametrize("ids", [ANALYSIS_IDS, ["toast", "navall", "navcfgbox"]], ids=["分析頁", "一般頁"])
def test_app_js_runs_without_reference_error(ids):
    out = subprocess.run(["node", str(RUN), str(APP), *ids], capture_output=True, text=True, timeout=60).stdout
    assert out.startswith("OK"), out
