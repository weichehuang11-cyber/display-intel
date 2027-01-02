"""panel-radar Wave 1（DI-UI-01～04、07、08）：手機／桌機分版 UI。不需網路與金鑰，資料全是虛構的。

雙視口（390×844 手機、1440×900 桌機）檢查用 Playwright：Playwright 在另一個 venv（DI_PW_PYTHON，預設
/workspace/felix-src/venv-fl/bin/python），瀏覽器用 DI_PW_CHROME（預設 /usr/bin/google-chrome）；兩個都找不到就 skip 並寫明原因。
設了 DI_WAVE1_REPORT 時，把逐項量測結果寫成 JSON 到那個路徑。
"""

import json
import os
import re
import shutil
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

# 虛構機型：(品牌, 機型, 尺寸, 技術, 解析度寬, 高, SDR, P3, 面板廠, Hz)
DEMO = [
    ("Alpha", "A14", 14, "IPS LCD", 1366, 768, 250, 45, "BOE", 60),
    ("Bravo", "B15", 15.6, "IPS LCD", 1920, 1080, 300, 62, "AUO", 144),
    ("Cyan", "C16", 16, "OLED", 2560, 1440, 400, 100, "Samsung Display", 120),
    ("Delta", "D14", 14, "OLED", 2560, 1600, 500, 100, "Samsung Display", 120),
    ("Echo", "E16", 16, "Mini LED", 3840, 2400, 600, 98, "AUO", 165),
    ("Foxtrot", "F13", 13.3, "IPS LCD", 2240, 1400, 350, 70, "BOE", 60),
    ("Golf", "G14", 14, "OLED", 2880, 1800, 450, 100, "Samsung Display", 120),
]


def _apply(spec: PanelSpec, d):
    _, _, _, _, w, h, sdr, p3, mk, hz = d
    spec.res_w, spec.res_h, spec.sdr_nits, spec.dci_p3_pct, spec.panel_maker, spec.refresh_hz = w, h, sdr, p3, mk, hz
    if spec.brand == "Bravo":
        spec.certifications = ["VESA DisplayHDR 400"]  # 「HD」不可因為 DisplayHDR 而中


def demo_recs():
    now = datetime(2026, 12, 20, tzinfo=timezone.utc)
    out = []
    for d in DEMO:
        r = PanelRecord(key=f"{d[0]}|{d[1]}", spec=PanelSpec(brand=d[0], model=d[1], size_inch=d[2], panel_tech=d[3]),
                        confidence=Confidence("B"), source_url="https://example.com", source_name="S",
                        first_seen=now, last_updated=now)
        _apply(r.spec, d)
        out.append(r)
    return out


def _js():
    return (web.STATIC / "app.js").read_text(encoding="utf-8")


def _css():
    return (web.STATIC / "app.css").read_text(encoding="utf-8")


# ---------------------------------------------------------------- DI-UI-03/04 解析度同義字整個詞比對

def test_res_words_and_palette_has_aliases():
    assert {"hd", "fhd", "qhd", "wqxga", "full hd", "2k", "2.2k"} <= set(web.RES_WORDS)
    assert all(w == w.lower() for w in web.RES_WORDS)
    rows = [web.model_row(r) for r in demo_recs()]
    p = web.palette_items(SimpleNamespace(rows=rows, issues=[]))
    assert p["rw"] == web.RES_WORDS
    by = {m[1]: m for m in p["models"]}
    assert "WQXGA" in by["Delta D14"][3].split() and "2560x1600" in by["Delta D14"][3]
    assert "HD" in by["Alpha A14"][3].split() and "FHD" not in by["Alpha A14"][3].split()
    assert by["Delta D14"][2] == '14" OLED 2560×1600 120Hz'  # 顯示的短規格不變


MATCH_PROG = r"""
var rm=resMatcher(RW);
function search(q){var w=rm.n(q).split(/\s+/).filter(Boolean);
  return ROWS.filter(function(r){var s=rm.n(r.x+' '+r.r+' '+(r.sz||'')+' '+(r.hz?r.hz+'hz':''));return w.every(function(x){return rm.hit(s,x)})}).map(function(r){return r.b})}
function pal(q){var w=rm.n(q).split(/\s+/).filter(Boolean);
  return PAL.filter(function(m){var s=rm.n(m[1]+' '+m[2]+' '+(m[3]||''));return w.every(function(x){return rm.hit(s,x)})}).map(function(m){return m[1]})}
var Q=['HD','hd','FHD','QHD','WQXGA','full hd','2K','2.2K','1920x1080','HDR','alp','OLED','qhd+','4K'];
var o={search:{},pal:{}};Q.forEach(function(q){o.search[q]=search(q);o.pal[q]=pal(q)});console.log(JSON.stringify(o));
"""


@pytest.mark.skipif(not shutil.which("node"), reason="沒有 node，無法執行 app.js 的比對函式")
def test_res_word_matching_search_and_palette_js():
    """查找頁與 Ctrl+K 用同一個 resMatcher：HD 不中 FHD／QHD（也不中 DisplayHDR、Full HD），WQXGA 找得到，數字寫法照舊子字串。"""
    src = re.search(r"function resMatcher\(.*?return \{n:n,hit:hit\}\}", _js(), re.S).group(0)
    rows = [web.model_row(r) for r in demo_recs()]
    p = web.palette_items(SimpleNamespace(rows=rows, issues=[]))
    prog = (src + ";var RW=" + json.dumps(web.RES_WORDS) + ";var ROWS=" + json.dumps(rows, ensure_ascii=False)
            + ";var PAL=" + json.dumps(p["models"], ensure_ascii=False) + ";" + MATCH_PROG)
    out = subprocess.run([shutil.which("node"), "-e", prog], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    r = json.loads(out.stdout)
    s, pl = r["search"], {k: [n.split()[0] for n in v] for k, v in r["pal"].items()}
    for res in (s, pl):
        assert res["HD"] == ["Alpha"] and res["hd"] == ["Alpha"]  # 1366×768 找得到；FHD、QHD、DisplayHDR、Full HD 都不中
        assert res["FHD"] == ["Bravo"] and res["full hd"] == ["Bravo"]
        assert res["QHD"] == ["Cyan"]  # QHD+（2560×1600）是另一個詞
        assert res["qhd+"] == ["Delta"] and res["WQXGA"] == ["Delta"]
        assert res["2K"] == ["Cyan"]  # 2.2K 不算 2K
        assert res["2.2K"] == ["Foxtrot"] and res["4K"] == ["Echo"]
        assert res["1920x1080"] == ["Bravo"]
    assert s["HDR"] == ["Bravo"]  # 不是解析度叫法的照舊子字串（DisplayHDR）
    assert s["alp"] == ["Alpha"] and set(s["OLED"]) == {"Cyan", "Delta", "Golf"}
    assert pl["alp"] == ["Alpha"]


def test_search_and_palette_js_use_word_matching():
    js = _js()
    pal = js.split("function palRender(")[1].split("function palOpen(")[0]
    assert "resMatcher(palData&&palData.rw)" in pal and "rm.hit(s,w)" in pal and "m[3]" in pal
    assert "s.indexOf(w)>=0})}" not in pal  # 不再是純子字串
    srch = js.split("// ---------- 查找機型")[1].split("// 存下的查找條件")[0]
    # DI-071：Wave 6A 把比對搬進 qMatch（仍是 RM.hit 整詞比對），查找區塊改呼叫 qMatch
    qm = js.split("function qMatch(")[1].split("\nfunction ")[0]
    assert "RM.hit(s,Q.words[i])" in qm and "s.indexOf(" not in qm
    assert "qMatch(r,Q,RM)" in srch and "resMatcher(JSON.parse(($('#reswords')" in srch
    for k in ("e.key==='/'", "e.key==='j'||e.key==='k'", "(e.key==='k'||e.key==='K')"):
        assert k in js  # 既有快捷鍵（/、j／k、Ctrl+K）都還在


# ---------------------------------------------------------------- DI-UI-01/02 手機版圖表

def test_mobile_charts_have_half_ticks_and_fit():
    rows = [web.model_row(r) for r in demo_recs()]
    d, m = web.chart_scatter(rows), web.chart_scatter(rows, web.CHM_W, web.CHM_H, web.CHM_PAD, sparse=True)
    assert web.CHM_W <= 360 and d["n"] == m["n"] == 7
    assert len(m["xt"]) <= (len(d["xt"]) + 1) // 2 and len(m["yt"]) <= (len(d["yt"]) + 1) // 2
    assert all(0 <= float(p["x"]) <= web.CHM_W and 0 <= float(p["y"]) <= web.CHM_H for p in m["pts"])
    mk = web.chart_makers(rows, w=web.CHM_W, mobile=True)
    assert mk["w"] == web.CHM_W and mk["bh"] >= 18
    assert all(136 + float(b["wo"]) + float(b["wl"]) + 70 <= web.CHM_W for b in mk["bars"])  # 右邊留給 14px 的款數字
    assert web.chart_makers(rows)["w"] == web.CH_W
    issues = [{"date": f"2026-{1 + i // 4:02d}-{1 + i % 4 * 7:02d}", "counts": {"new": i % 5}} for i in range(26)][::-1]
    di, mi = web.chart_issue_counts(issues), web.chart_issue_counts(issues, w=web.CHM_W, h=web.CHM_H, pad=web.CHM_PAD, labels=2)
    assert sum(b["label"] for b in mi["bars"]) < sum(b["label"] for b in di["bars"])
    assert all(float(b["x"]) + float(b["w"]) <= web.CHM_W for b in mi["bars"])
    # 日期刻度不重疊：相鄰兩個刻度至少隔 44px（14px 字寫 MM-DD 大約 40px）
    xs = [float(b["lx"]) for b in mi["bars"] if b["label"]]
    assert all(b - a >= 44 for a, b in zip(xs, xs[1:]))
    css = _css()
    mfs = float(re.search(r"svg\.chart\.mchart \.ax\{font-size:(\d+)px\}", css).group(1))
    assert mfs * min(370, web.CHM_W) / web.CHM_W >= 13  # 390 寬手機（內容約 370）實際字級


def _site(tmp_path):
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
    by_brand = {r.spec.brand: r for r in app.snap.records.values()}
    for d in DEMO:
        _apply(by_brand[d[0]].spec, d)
    app.snap.rows = [web.model_row(r) for r in app.snap.records.values() if r.confidence != Confidence.E]
    app.snap.issues = [{"date": (datetime(2026, 12, 20) - timedelta(days=7 * i)).strftime("%Y-%m-%d"),
                        "counts": {"new": (i * 3) % 7 + 1, "updated": i % 3, "rumor_confirmed": 0, "rumor": 0, "platform": 0,
                                   "fab": 0, "industry": 0}} for i in range(12)]
    srv = ThreadingHTTPServer(("127.0.0.1", 0), web.make_handler(app))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    keys = {r.spec.brand: r.key for r in app.snap.records.values()}
    return app, srv, base, keys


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


def _login(base):
    code, h, _ = _get(base + "/login", data=b"password=demo%20pass%20123")
    assert code == 303
    return h.get("Set-Cookie", "").split(";")[0]


@pytest.fixture
def demo_site(tmp_path):
    app, srv, base, keys = _site(tmp_path)
    yield app, base, keys, _login(base)
    srv.shutdown()


def test_pages_render_desktop_and_mobile_versions(demo_site):
    app, base, keys, c = demo_site
    _, _, an = _get(base + "/analysis", c)
    for i in ("ch-scatter", "ch-scatter-m", "ch-makers", "ch-makers-m"):
        assert f'id="{i}"' in an
    assert f'viewBox="0 0 {web.CH_W} {web.CH_H}"' in an and f'viewBox="0 0 {web.CHM_W} {web.CHM_H}"' in an
    # DI-071：散點、面板廠兩張圖的表格一定在；之後新增的表格（技術提及、OLED 滲透率）不再寫死總數
    assert '看成表格（' in an and an.count('class="charttable"') >= 2 and 'style="' not in an
    _, _, iss = _get(base + "/issues", c)
    assert 'id="ch-issues"' in iss and 'id="ch-issues-m"' in iss and 'class="chart dchart"' in iss
    _, _, sp = _get(base + "/search", c)
    for i in ('id="fopen"', 'id="fdrawer"', 'id="fclose"', 'id="fdone"', 'id="fcards"', 'id="ftable"', 'id="reswords"', 'id="fq"'):
        assert i in sp
    assert json.loads(sp.split('id="reswords" type="application/json">')[1].split("</script>")[0]) == web.RES_WORDS
    assert "style=" not in sp.split("<main")[-1]
    k3 = "&".join("k=" + urllib.request.quote(keys[b]) for b in ("Alpha", "Bravo", "Cyan"))
    _, _, c3 = _get(base + "/compare?" + k3, c)
    assert c3.count('class="card mcard"') == 2 and "桌機可並排多款" in c3 and 'id="cmptable"' in c3
    assert 'class="dmark"' in c3 and 'class="mrow diff"' in c3
    _, _, c2 = _get(base + "/compare?" + "&".join("k=" + urllib.request.quote(keys[b]) for b in ("Alpha", "Bravo")), c)
    assert c2.count('class="card mcard"') == 2 and "桌機可並排多款" not in c2
    css = _css()
    m640 = css.split("/* 1.18.0 Wave 1")[1]
    assert "@media (max-width:640px)" in m640 and ".fwrap{display:none}" in m640 and ".dcmp{display:none}" in m640
    assert re.search(r"\.filters input,\.filters select\{font-size:16px", m640)


# ---------------------------------------------------------------- 雙視口（Playwright）

PW_PY = os.environ.get("DI_PW_PYTHON", "/workspace/felix-src/venv-fl/bin/python")
PW_CHROME = os.environ.get("DI_PW_CHROME", "/usr/bin/google-chrome")

PW_SCRIPT = r'''
import json, sys
from playwright.sync_api import sync_playwright
base, cookie, keys, chrome, out_path = sys.argv[1], sys.argv[2], json.loads(sys.argv[3]), sys.argv[4], sys.argv[5]
name, val = cookie.split("=", 1)
CHARTS = """() => Array.from(document.querySelectorAll('svg.chart')).filter(s => s.getBoundingClientRect().width > 0).map(s => {
  const w = s.getBoundingClientRect().width, vb = s.viewBox.baseVal.width;
  const fs = Array.from(s.querySelectorAll('text.ax')).map(t => parseFloat(getComputedStyle(t).fontSize));
  return {id: s.id, w: Math.round(w * 10) / 10, vb: vb, minpx: fs.length ? Math.round(Math.min(...fs) * w / vb * 10) / 10 : null}})"""
VIS = """s => { const e = document.querySelector(s); if (!e) return false; const r = e.getBoundingClientRect();
  return r.width > 0 && r.height > 0 && getComputedStyle(e).visibility !== 'hidden' }"""
H = "s => { const e = document.querySelector(s); return e ? Math.round(e.getBoundingClientRect().height * 10) / 10 : 0 }"
TEXTS = "s => Array.from(document.querySelectorAll(s)).filter(e => e.getBoundingClientRect().width > 0).map(e => e.textContent.trim())"
SW = "() => document.documentElement.scrollWidth"

def run(p, label, ctx_kw):
    b = p.chromium.launch(executable_path=chrome, args=["--no-sandbox"])
    ctx = b.new_context(**ctx_kw)
    ctx.add_cookies([{"name": name, "value": val, "url": base}])
    pg = ctx.new_page()
    r = {"viewport": ctx_kw["viewport"], "sw": {}}
    mobile = ctx_kw["viewport"]["width"] <= 640
    for path in ("/analysis", "/issues"):
        pg.goto(base + path); pg.wait_for_load_state("networkidle")
        r["charts" + path.replace("/", "_")] = pg.evaluate(CHARTS)
        r["sw"][path] = pg.evaluate(SW)
    pg.goto(base + "/search"); pg.wait_for_load_state("networkidle")
    r["sw"]["/search"] = pg.evaluate(SW)
    r["search"] = {"fopen_visible": pg.evaluate(VIS, "#fopen"), "cards_visible": pg.evaluate(VIS, "#fcards"),
                   "table_visible": pg.evaluate(VIS, "#ftable"), "n_cards": len(pg.evaluate(TEXTS, "#fcards > li")),
                   "n_table_cols": pg.evaluate("() => document.querySelectorAll('#ftable thead th').length"),
                   "fq_font": pg.evaluate("() => parseFloat(getComputedStyle(document.querySelector('#fq')).fontSize)")}
    res_sel = "#fcards .fchead a" if mobile else "#ftable tbody td:nth-child(2) a"
    if mobile:
        s = r["search"]
        s["fopen_h"] = pg.evaluate(H, "#fopen")
        s["card_cmp_min_h"] = pg.evaluate("() => Math.min(...Array.from(document.querySelectorAll('#fcards button.cmpadd')).map(e => e.getBoundingClientRect().height))")
        s["drawer_before"] = pg.evaluate(VIS, "#fdrawer")
        pg.tap("#fopen"); pg.wait_for_timeout(150)
        s["drawer_open"] = pg.evaluate(VIS, "#fdrawer")
        s["fclose_h"] = pg.evaluate(H, "#fclose"); s["fdone_h"] = pg.evaluate(H, "#fdone")
        s["drawer_min_font"] = pg.evaluate("() => Math.min(...Array.from(document.querySelectorAll('#fdrawer input:not([type=checkbox]),#fdrawer select')).map(e => parseFloat(getComputedStyle(e).fontSize)))")
        s["drawer_min_ctrl_h"] = pg.evaluate("() => Math.min(...Array.from(document.querySelectorAll('#fdrawer input:not([type=checkbox]),#fdrawer select,#fdrawer button')).filter(e => e.getBoundingClientRect().width > 0).map(e => e.getBoundingClientRect().height))")
        s["sw_drawer_open"] = pg.evaluate(SW)
        pg.tap("#fclose"); pg.wait_for_timeout(150)
        s["drawer_closed"] = not pg.evaluate(VIS, "#fdrawer")
    else:
        s = r["search"]
        s["filters_left_of_table"] = pg.evaluate("() => { const f = document.querySelector('#filters').getBoundingClientRect(), t = document.querySelector('.fwrap').getBoundingClientRect(); return f.right <= t.left + 1 && f.top < t.bottom }")
        pg.click("h1"); pg.keyboard.press("/")
        s["slash_focus"] = pg.evaluate("() => document.activeElement && document.activeElement.id")
        pg.click("h1"); pg.keyboard.press("j")
        s["j_marks_row"] = pg.evaluate("() => !!document.querySelector('#ftable tbody tr.kcur')")
    for q in ("HD", "WQXGA", "FHD"):
        pg.fill("#fq", q); pg.wait_for_timeout(100)
        r["search"]["q_" + q] = pg.evaluate(TEXTS, res_sel)
    pg.fill("#fq", ""); pg.wait_for_timeout(100)
    pal = {}
    for q in ("WQXGA", "HD"):
        pg.click("h1"); pg.keyboard.press("Control+k"); pg.wait_for_selector(".pal input"); pg.wait_for_timeout(400)
        pg.fill(".pal input", q); pg.wait_for_timeout(150)
        pal[q] = [t for t in pg.evaluate("() => Array.from(document.querySelectorAll('.pal li')).map(li => [li.children[0].textContent, li.children[1] ? li.children[1].textContent : ''])") if t[1] not in ("頁面", "期數", "全部欄位")]
        pg.keyboard.press("Escape")
    r["palette"] = pal
    for n, ks in (("cmp3", ["Alpha", "Bravo", "Cyan"]), ("cmp2", ["Alpha", "Delta"])):
        pg.goto(base + "/compare?" + "&".join("k=" + keys[k] for k in ks)); pg.wait_for_load_state("networkidle")
        r[n] = {"cards": len(pg.evaluate(TEXTS, ".mcard")), "matrix_visible": pg.evaluate(VIS, "#cmptable"),
                "matrix_cols": pg.evaluate("() => document.querySelectorAll('#cmptable thead th').length"),
                "hint_visible": pg.evaluate(VIS, ".mcmphint"), "diff_marks": len(pg.evaluate(TEXTS, ".mcard .dmark")),
                "del_min_h": pg.evaluate("() => { const b = Array.from(document.querySelectorAll('button.cmpdel')).filter(e => e.getBoundingClientRect().width > 0); return b.length ? Math.min(...b.map(e => e.getBoundingClientRect().height)) : 0 }"),
                "sw": pg.evaluate(SW)}
        r["sw"]["/compare(" + n + ")"] = r[n]["sw"]
    b.close()
    return r

with sync_playwright() as p:
    out = {"mobile": run(p, "mobile", {"viewport": {"width": 390, "height": 844}, "is_mobile": True, "has_touch": True, "device_scale_factor": 3}),
           "desktop": run(p, "desktop", {"viewport": {"width": 1440, "height": 900}})}
open(out_path, "w", encoding="utf-8").write(json.dumps(out, ensure_ascii=False, indent=1))
'''


def _pw_ready() -> str:
    if not Path(PW_PY).exists():
        return f"找不到 Playwright 的 Python：{PW_PY}"
    if not Path(PW_CHROME).exists():
        return f"找不到瀏覽器：{PW_CHROME}"
    r = subprocess.run([PW_PY, "-c", "import playwright.sync_api"], capture_output=True, timeout=60)
    return "" if r.returncode == 0 else "Playwright 的 Python 沒裝 playwright"


def test_dual_viewport_browser(demo_site, tmp_path):
    why = _pw_ready()
    if why:
        pytest.skip(why)
    _, base, keys, c = demo_site
    script, out = tmp_path / "pw_check.py", tmp_path / "pw_out.json"
    script.write_text(PW_SCRIPT, encoding="utf-8")
    qk = {b: urllib.request.quote(k, safe="") for b, k in keys.items()}
    p = subprocess.run([PW_PY, "-I", str(script), base, c, json.dumps(qk), PW_CHROME, str(out)],
                       capture_output=True, text=True, timeout=300)
    assert p.returncode == 0, p.stderr[-3000:]
    r = json.loads(out.read_text(encoding="utf-8"))
    if os.environ.get("DI_WAVE1_REPORT"):
        Path(os.environ["DI_WAVE1_REPORT"]).write_text(json.dumps(r, ensure_ascii=False, indent=1), encoding="utf-8")
    m, d = r["mobile"], r["desktop"]
    # 390：三張圖都是手機版、座標字實際 ≥ 13px；頁面不水平捲動
    mc = m["charts_analysis"] + m["charts_issues"]
    assert sorted(x["id"] for x in mc) == ["ch-issues-m", "ch-makers-m", "ch-scatter-m"], mc
    assert all(x["minpx"] >= 13 for x in mc), mc
    assert all(v <= 390 for v in m["sw"].values()), m["sw"]
    s = m["search"]
    assert s["fopen_visible"] and s["cards_visible"] and not s["table_visible"] and s["n_cards"] == len(DEMO)
    assert s["fopen_h"] >= 44 and s["card_cmp_min_h"] >= 44 and s["fclose_h"] >= 44 and s["fdone_h"] >= 44
    assert not s["drawer_before"] and s["drawer_open"] and s["drawer_closed"] and s["sw_drawer_open"] <= 390
    assert s["drawer_min_font"] >= 16 and s["fq_font"] >= 16 and s["drawer_min_ctrl_h"] >= 44
    assert m["cmp3"]["cards"] == 2 and m["cmp3"]["hint_visible"] and not m["cmp3"]["matrix_visible"] and m["cmp3"]["diff_marks"] > 0
    assert m["cmp2"]["cards"] == 2 and not m["cmp2"]["hint_visible"] and m["cmp2"]["del_min_h"] >= 44
    # 1440：圖表維持 640 寬；左篩選＋完整表格；比較是矩陣
    dc = d["charts_analysis"] + d["charts_issues"]
    assert sorted(x["id"] for x in dc) == ["ch-issues", "ch-makers", "ch-scatter"] and all(x["w"] == 640 for x in dc), dc
    assert all(v <= 1440 for v in d["sw"].values()), d["sw"]
    s = d["search"]
    assert s["table_visible"] and not s["cards_visible"] and not s["fopen_visible"] and s["n_table_cols"] == 14
    assert s["filters_left_of_table"] and s["slash_focus"] == "fq" and s["j_marks_row"]
    assert d["cmp3"]["matrix_visible"] and d["cmp3"]["matrix_cols"] == 4 and d["cmp3"]["cards"] == 0
    # 兩種視口的查找與 Ctrl+K：HD 只中 1366×768、WQXGA 找得到
    for v in (m, d):
        assert v["search"]["q_HD"] == ["Alpha A14" if v is m else "A14"], v["search"]
        assert v["search"]["q_WQXGA"] == ["Delta D14" if v is m else "D14"]
        assert [x[0] for x in v["palette"]["WQXGA"]] == ["Delta D14"], v["palette"]
        assert [x[0] for x in v["palette"]["HD"]] == ["Alpha A14"], v["palette"]
