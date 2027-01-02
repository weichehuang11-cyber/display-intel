"""panel-radar Wave 3 Batch 3A（DI-UI-05／06／09／10／11）：手機 × 桌機分版 UI 收尾。資料全是虛構的，不需網路與金鑰。

瀏覽器量測（390×844、1440×900）用 Playwright：Python 在 DI_PW_PYTHON（預設 /workspace/felix-src/venv-fl/bin/python），
瀏覽器在 DI_PW_CHROME（預設 /usr/bin/google-chrome）；找不到就 skip 並寫明原因。
"""

import json
import os
import re
import subprocess
import threading
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

from panel_radar import verify, web
from panel_radar.db import DB
from panel_radar.schema import Confidence, Extraction, PanelRecord, PanelSpec, RawArticle

NOW = datetime(2026, 12, 20, tzinfo=timezone.utc)


def rec(brand, model, size=16, tech="OLED", w=None, h=None, hz=120, sdr=400, p3=100, conf="B", res_inferred=None):
    s = PanelSpec(brand=brand, model=model, size_inch=size, panel_tech=tech)
    s.res_w, s.res_h, s.refresh_hz, s.sdr_nits, s.dci_p3_pct = w, h, hz, sdr, p3
    r = PanelRecord(key=f"{brand}|{model}", spec=s, confidence=Confidence(conf), source_url="https://example.com",
                    source_name="S", first_seen=NOW, last_updated=NOW)
    if res_inferred:
        r.res_inferred = res_inferred
    return r


def snap_of(recs):
    return SimpleNamespace(records={r.key: r for r in recs}, rows=[web.model_row(r) for r in recs])


def _css():
    return (web.STATIC / "app.css").read_text(encoding="utf-8")


def _js():
    return (web.STATIC / "app.js").read_text(encoding="utf-8")


def _tpl(name):
    return (Path(web.__file__).parent / "templates" / "web" / name).read_text(encoding="utf-8")


# ---------------------------------------------------------------- DI-UI-05「2K」只有一種口徑

def _words(row):
    return row["x"].lower().split()


def test_2k_single_definition_matches_howto():
    with_2k = [k for k, v in web.RES_ALIASES.items() if "2K" in v]
    assert with_2k == [web.RES_2K] == [(2560, 1440)]
    assert "2k" in web.RES_WORDS
    q = web.model_row(rec("Qfake", "Q1", w=2560, h=1440))
    t = web.model_row(rec("Tfake", "T1", w=2160, h=1440))
    w = web.model_row(rec("Wfake", "W1", w=2560, h=1600))
    assert "2k" in _words(q) and "2k" not in _words(t) and "2k" not in _words(w)
    assert "2.5k" in _words(w)
    howto = _tpl("howto.html")
    m = re.search(r'<span id="res2k">(.*?)</span>', howto)
    assert m, "怎麼用頁要寫明 2K 的口徑"
    note = m.group(1)
    w2k, h2k = web.RES_2K
    assert f"「2K」只指 {w2k}×{h2k}" in note and "2160×1440 不算 2K" in note


# ---------------------------------------------------------------- DI-UI-06 相似機型納入長寬比

def test_similar_penalizes_different_aspect_ratio():
    me = rec("Mfake", "M16", w=2560, h=1600)                 # 16:10
    same_res_169 = rec("Nfake", "N16", w=2560, h=1440)       # 16:9：水平解析度一樣，以前距離 0
    other_1610 = rec("Ofake", "O16", w=2880, h=1800)         # 16:10：水平差 320
    snap = snap_of([me, same_res_169, other_1610])
    out = web.similar_models(snap, me.key)
    by = {o["b"]: o for o in out}
    assert [o["b"] for o in out][0] == "Ofake", out          # 同長寬比的排前面
    assert by["Ofake"]["dist"] == pytest.approx(0.5)
    assert "Nfake" not in by or by["Nfake"]["dist"] >= web.SIMILAR_ASPECT
    assert "長寬比" in by["Ofake"]["why"] or by["Ofake"]["why"].startswith("相近")
    if "Nfake" in by:
        assert "長寬比" not in by["Nfake"]["why"]


def test_similar_aspect_not_estimated_when_missing():
    me = rec("Mfake", "M16", w=2560, h=1600)
    no_h = rec("Pfake", "P16", w=2560, h=None)               # 缺高：不比長寬比、不另外扣分
    inferred = rec("Rfake", "R16", w=None, h=None, res_inferred="2560x1440")  # 只有推算解析度：不拿來算長寬比
    out = {o["b"]: o for o in web.similar_models(snap_of([me, no_h, inferred]), me.key)}
    assert out["Pfake"]["dist"] == pytest.approx(0.0) and "長寬比" not in out["Pfake"]["why"]
    assert out["Rfake"]["dist"] == pytest.approx(web.SIMILAR_MISSING) and "長寬比" not in out["Rfake"]["why"]
    assert web._aspect({"rw": 2560, "rh": 0}) is None and web._aspect({"rw": 0, "rh": 1600}) is None
    assert "rh" in web.SIMILAR_INPUTS
    assert "長寬比" in _tpl("model.html")


# ---------------------------------------------------------------- DI-UI-09／10／11 靜態檢查

def _wave3a_css():
    return _css().split("/* Wave 3A（DI-UI-09／10／11） */")[1]


def test_css_touch_and_font_rules():
    c = _wave3a_css()
    assert re.search(r"@media \(pointer:coarse\),\(max-width:640px\)\{\s*/\*.*?\*/\s*\.charttable>summary\{min-height:44px", c, re.S)
    mob = c.split("@media (max-width:640px){")[1]
    assert ".tabbar>a,.tabbar>details>summary{font-size:max(13px,.8125rem)}" in mob
    assert ".stat span{font-size:max(13px,.8125rem)}" in mob


def test_analysis_sections_wrapped_and_js_collapses_mobile_only():
    t = _tpl("analysis.html")
    ids = re.findall(r'<details class="ansec" open><summary><h2 id="(\w+)">', t)
    assert ids == ["wow", "tech", "qt", "price", "bm", "cross", "profile", "median", "rumor", "fill"]
    assert '<h2 id="charts">' in t and '<h2 id="makers">' in t           # 主要區塊不包
    # 4 個「看成表格」：散點、面板廠、自選期間的技術提及、OLED 滲透率（DI-071：原本寫死 2，後來新增表格沒改測試）
    assert t.count('class="charttable"') == 4 and 'style="' not in t
    js = _js().split("DI-UI-11")[1]
    assert "matchMedia('(max-width:640px)')" in js and "d.open=false" in js and "beforeprint" in js


# ---------------------------------------------------------------- 渲染 + 雙視口量測

DEMO = [("Alpha", "A14", 14, "IPS LCD", 1920, 1200, 300, 60, 60), ("Bravo", "B15", 15.6, "IPS LCD", 1920, 1080, 350, 70, 144),
        ("Cyan", "C16", 16, "OLED", 2560, 1440, 400, 100, 120), ("Delta", "D14", 14, "OLED", 2560, 1600, 500, 100, 120),
        ("Echo", "E16", 16, "Mini LED", 3840, 2400, 600, 98, 165), ("Golf", "G14", 14, "OLED", 2880, 1800, 450, 100, 120)]


def _apply(spec, d):
    spec.res_w, spec.res_h, spec.sdr_nits, spec.dci_p3_pct, spec.refresh_hz = d[4], d[5], d[6], d[7], d[8]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def _get(url, cookie="", data=None):
    op = urllib.request.build_opener(_NoRedirect)
    try:
        r = op.open(urllib.request.Request(url, data=data, headers={"Cookie": cookie} if cookie else {}), timeout=20)
        return r.status, dict(r.headers), r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read().decode("utf-8", "replace")


@pytest.fixture
def site(tmp_path):
    db = DB(tmp_path / "panel-radar.sqlite")
    for d in DEMO:
        a = RawArticle(url=f"https://example.com/{d[0].lower()}", title=f"{d[0]} {d[1]} laptop", source="S",
                       source_type="official", content=f"{d[0]} {d[1]} has a {d[2]}-inch {d[3]} panel.",
                       published=datetime.now(timezone.utc))
        verify.ingest(db, [(a, Extraction(relevant=True, panels=[PanelSpec(brand=d[0], model=d[1], size_inch=d[2],
                                                                           panel_tech=d[3])]), [])])
    db.mark_reported([e["id"] for e in db.unreported_events()])
    db.conn.execute("UPDATE events SET reported_at = ?", ((datetime.now(timezone.utc) - timedelta(days=1)).isoformat(),))
    db.conn.commit()
    db.close()
    (tmp_path / "corr").mkdir()
    cfg = {"report": {"database": str(tmp_path / "panel-radar.sqlite"), "output_dir": str(tmp_path / "out")},
           "corrections_dir": str(tmp_path / "corr"), "corrections": [], "price": {}}
    app = web.App(web.Settings(repo_dir=tmp_path, state_dir=tmp_path / "state", password="demo pass 123",
                               cookie_secure=False), cfg)
    app.rebuild()
    by = {r.spec.brand: r for r in app.snap.records.values()}
    for d in DEMO:
        _apply(by[d[0]].spec, d)
    app.snap.rows = [web.model_row(r) for r in app.snap.records.values() if r.confidence != Confidence.E]
    srv = ThreadingHTTPServer(("127.0.0.1", 0), web.make_handler(app))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    code, h, _ = _get(base + "/login", data=b"password=demo%20pass%20123")
    assert code == 303
    yield base, h.get("Set-Cookie", "").split(";")[0], {r.spec.brand: r.key for r in app.snap.records.values()}
    srv.shutdown()


def test_pages_render(site):
    base, c, keys = site
    _, _, an = _get(base + "/analysis", c)
    assert an.count('<details class="ansec" open>') == 10 and 'id="ch-scatter"' in an
    _, _, ho = _get(base + "/howto", c)
    assert 'id="res2k"' in ho and "2560×1440" in ho
    _, _, mo = _get(base + "/model?k=" + urllib.request.quote(keys["Delta"]), c)
    assert "長寬比" in mo


PW_PY = os.environ.get("DI_PW_PYTHON", "/workspace/felix-src/venv-fl/bin/python")
PW_CHROME = os.environ.get("DI_PW_CHROME", "/usr/bin/google-chrome")
PW_SCRIPT = r'''
import json, sys
from playwright.sync_api import sync_playwright
base, cookie, chrome, out_path = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4]
name, val = cookie.split("=", 1)
FS = """s => Array.from(document.querySelectorAll(s)).filter(e => e.getBoundingClientRect().width > 0).map(e => parseFloat(getComputedStyle(e).fontSize))"""
SEC = "() => Array.from(document.querySelectorAll('details.ansec')).map(d => d.open)"
SUMH = "() => Array.from(document.querySelectorAll('details.charttable>summary')).filter(e => e.getBoundingClientRect().width > 0).map(e => e.getBoundingClientRect().height)"
res = {}
with sync_playwright() as p:
    b = p.chromium.launch(executable_path=chrome, args=["--no-sandbox"])
    for label, vw, vh in (("mobile", 390, 844), ("desktop", 1440, 900)):
        ctx = b.new_context(viewport={"width": vw, "height": vh}, has_touch=(label == "mobile"), is_mobile=(label == "mobile"))
        ctx.add_cookies([{"name": name, "value": val, "url": base}])
        pg = ctx.new_page()
        r = {}
        pg.goto(base + "/analysis"); pg.wait_for_load_state("load")
        r["sec_open"] = pg.evaluate(SEC)
        r["summary_h"] = pg.evaluate(SUMH)
        r["tab_fs"] = pg.evaluate(FS, ".tabbar>a>span:not(.ic):not(.badge), .tabbar>details>summary>span:not(.ic)")
        pg.goto(base + "/analysis#tech"); pg.wait_for_load_state("load")
        r["hash_open"] = pg.evaluate("() => document.getElementById('tech').closest('details').open")
        pg.goto(base + "/"); pg.wait_for_load_state("load")
        r["stat_fs"] = pg.evaluate(FS, ".stat span")
        res[label] = r
        ctx.close()
    b.close()
json.dump(res, open(out_path, "w"))
'''


def _pw_ready() -> str:
    if not Path(PW_PY).exists():
        return f"找不到 Playwright 的 Python：{PW_PY}"
    if not Path(PW_CHROME).exists():
        return f"找不到瀏覽器：{PW_CHROME}"
    r = subprocess.run([PW_PY, "-c", "import playwright.sync_api"], capture_output=True, timeout=60)
    return "" if r.returncode == 0 else "Playwright 的 Python 沒裝 playwright"


def test_dual_viewport_browser(site, tmp_path):
    why = _pw_ready()
    if why:
        pytest.skip(why)
    base, c, _ = site
    script, out = tmp_path / "pw3a.py", tmp_path / "pw3a.json"
    script.write_text(PW_SCRIPT, encoding="utf-8")
    p = subprocess.run([PW_PY, "-I", str(script), base, c, PW_CHROME, str(out)], capture_output=True, text=True, timeout=300)
    assert p.returncode == 0, p.stderr[-3000:]
    r = json.loads(out.read_text(encoding="utf-8"))
    if os.environ.get("DI_WAVE3A_REPORT"):
        Path(os.environ["DI_WAVE3A_REPORT"]).write_text(json.dumps(r, ensure_ascii=False, indent=1), encoding="utf-8")
    m, d = r["mobile"], r["desktop"]
    # DI-UI-11：390 收合、1440 全展開；手機帶錨點時那一區打開
    assert len(m["sec_open"]) == 10 and not any(m["sec_open"]), m
    assert len(d["sec_open"]) == 10 and all(d["sec_open"]), d
    assert m["hash_open"] and d["hash_open"]
    # DI-UI-09：390 下「看成表格」≥ 44px
    assert m["summary_h"] and min(m["summary_h"]) >= 44, m["summary_h"]
    # DI-UI-10：390 下分頁列與統計卡標籤 ≥ 13px
    assert m["tab_fs"] and min(m["tab_fs"]) >= 13, m["tab_fs"]
    assert all(x >= 13 for x in m["stat_fs"]), m["stat_fs"]  # 首頁沒有統計卡時是空清單（結果報告要註明）
