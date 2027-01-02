"""Wave 5A（I16–I20）：關注分組、料號／品牌／技術關注、存下條件的新機提醒、各自門檻、靜音品牌。
只用虛構的合成資料，不讀 data/panel-radar.sqlite。"""
from __future__ import annotations

import http.client
import json
import shutil
import subprocess
import threading
from datetime import timedelta
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote, urlencode

import pytest

from panel_radar import signals, web
from panel_radar.schema import Confidence, PanelRecord, PanelSpec

APP_JS = Path(web.__file__).parent / "web_static" / "app.js"
PW = "test-only-password-0001"


def rec(key, brand, model, pm, tech, sdr, days_ago):
    at = web.now_utc() - timedelta(days=days_ago)
    return PanelRecord(key=key, spec=PanelSpec(brand=brand, model=model, panel_model=pm, panel_tech=tech, sdr_nits=sdr,
                                                size_inch=14.0),
                       confidence=Confidence.A, source_url="https://example.com/x", source_name="虛構來源",
                       first_seen=at, last_updated=at)


A = rec("ZetaBrand|Alpha One|14|OLED|", "ZetaBrand", "Alpha One", "PM-001", "OLED", 400, 30)
B = rec("Omicron|Beta Two|14|IPS LCD|", "Omicron", "Beta Two", "PM-002", "IPS LCD", 300, 40)
N = rec("Kappa|Nova Three|14|OLED|", "Kappa", "Nova Three", "PM-001", "OLED", 500, 2)


def mk(id_, brand, title, cat="other"):
    return {"id": id_, "iso": "", "date": "", "age": 1.0, "cat": cat, "cat_label": "產業", "tags": [], "title": title,
            "summary": "", "conf": "A", "supplier": "", "fresh": "新", "fresh_c": "f1", "src": "", "url": "", "link": "",
            "brand": brand, "brand_model": "", "fab_status": "", "x": title.lower()}


MARKET = [mk(1, "ZetaBrand", "ZetaBrand 虛構訊號甲"), mk(2, "", "Omicron 虛構訊號乙"), mk(3, "", "與品牌無關的虛構訊號丙")]
TREND = [web._signal("bm:ZetaBrand:FabX", "品牌 × 面板廠", "第一次看到 ZetaBrand 用 FabX 的面板", "", "/search"),
         web._signal("tech:Foo:2026-W52", "技術提及率", "虛構技術趨勢丁", "", "/analysis#tech", 10, 10)]


def snap_of(recs, market=MARKET, trend=TREND):
    return web.Snapshot(built=web.now_utc(), records={r.key: r for r in recs}, rows=[web.model_row(r) for r in recs],
                        base_updated={r.key: r.last_updated.isoformat() for r in recs}, events={}, issues=[],
                        issue_by_date={}, issue_search=[], analysis={}, signals=list(trend), commit="test", data_at="",
                        last_run={}, overlay={}, market=list(market))


def changed(r, sdr):
    return r.model_copy(update={"spec": r.spec.model_copy(update={"sdr_nits": sdr})})


@pytest.fixture()
def site(tmp_path):
    app = web.App(web.Settings(state_dir=tmp_path / "state", password=PW, cookie_secure=False), {})
    app.snap = snap_of([A, B])
    srv = ThreadingHTTPServer(("127.0.0.1", 0), web.make_handler(app))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    token, _ = app.auth.login(PW, "127.0.0.1")
    port = srv.server_address[1]

    def req(method, path, form=None):
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        h = {"Cookie": "di_s=" + token, "Sec-Fetch-Site": "same-origin"}
        body = None
        if form is not None:
            body = urlencode(form).encode("utf-8")
            h["Content-Type"] = "application/x-www-form-urlencoded"
        c.request(method, path, body=body, headers=h)
        r = c.getresponse()
        out = (r.status, r.getheader("Location") or "", r.read().decode("utf-8"))
        c.close()
        return out

    yield app, req
    srv.shutdown()
    srv.server_close()


# ---------------------------------------------------------------- I16 分組
def test_i16_groups_and_ungrouped(site):
    app, req = site
    app.state.set_watch(A.key, web.watch_snapshot(A))
    app.state.set_watch(B.key, web.watch_snapshot(B))
    st, loc, _ = req("POST", "/watch/prefs", {"key": A.key, "group": "客戶專案", "back": "/"})
    assert st == 303 and loc.startswith("/?wp=ok")
    # 自己取名的新分組
    assert req("POST", "/watch/prefs", {"key": B.key, "group": "", "group_new": "", "back": "/"})[0] == 303
    items = web.watch_items(app.snap, app.state.watches(), app.state.watch_prefs())
    g = {w["k"]: w["group"] for w in items}
    assert g == {A.key: "客戶專案", B.key: ""}
    # watch.json 舊格式不變：只有 at、snap
    raw = json.loads((app.state.root / "watch.json").read_text(encoding="utf-8"))
    assert all(set(v) == {"at", "snap"} for v in raw.values())
    _, _, html = req("GET", "/?wg=" + quote("客戶專案"))
    assert "Alpha One" in html and "Beta Two" not in html and 'id="wgroups"' in html
    _, _, html = req("GET", "/?wg=_none")
    assert "Beta Two" in html and "Alpha One" not in html and "未分組（1）" in html
    _, _, html = req("GET", "/")
    assert "Alpha One" in html and "Beta Two" in html and "客戶專案（1）" in html and "競品（0）" in html
    req("POST", "/watch/prefs", {"key": B.key, "group": "", "group_new": "自訂組", "back": "/"})
    assert web.watch_groups(web.watch_items(app.snap, app.state.watches(), app.state.watch_prefs()),
                            app.state.watch_prefs())[3]["name"] == "自訂組"
    # 沒在關注的 key 不收
    assert "wp=bad" in req("POST", "/watch/prefs", {"key": "nope", "group": "競品"})[1]


# ---------------------------------------------------------------- I17 料號、品牌、技術
def test_i17_target_watch_with_type(site):
    app, req = site
    app.state.set_watch(B.key, web.watch_snapshot(B))  # 舊的機型關注
    st, loc, _ = req("POST", "/watch/target", {"type": "pm", "val": "PM-001", "back": "/model?k=" + quote(A.key, safe="")})
    assert st == 303 and "wt=on" in loc
    req("POST", "/watch/target", {"type": "brand", "val": "Omicron", "back": "/"})
    raw = json.loads((app.state.root / "watch.json").read_text(encoding="utf-8"))
    assert set(raw["pm:PM-001"]) == {"at", "snap"} and list(raw["pm:PM-001"]["snap"]) == [A.key]
    assert app.state.watch_prefs()["types"] == {"pm:PM-001": "pm", "brand:Omicron": "brand"}
    items = {w["k"]: w for w in web.watch_items(app.snap, app.state.watches(), app.state.watch_prefs())}
    assert items[B.key]["type"] == "model" and items[B.key]["changes"] == [] and not items[B.key]["missing"]
    assert items["pm:PM-001"]["type_label"] == "料號" and items["brand:Omicron"]["type_label"] == "品牌"
    _, _, html = req("GET", "/")
    assert "料號 PM-001" in html and '<span class="tag">料號</span>' in html and "品牌 Omicron" in html
    assert '<span class="tag">機型</span>' in html
    # 料號底下多了一款新機、原本那款亮度變了 → 變動
    app.snap = snap_of([changed(A, 450), B, N])
    items = {w["k"]: w for w in web.watch_items(app.snap, app.state.watches(), app.state.watch_prefs())}
    labels = [c["label"] for c in items["pm:PM-001"]["changes"]]
    assert "新增機型" in labels and "ZetaBrand Alpha One SDR 亮度" in labels
    assert items["brand:Omicron"]["changes"] == [] and items[B.key]["changes"] == []
    un = web.unseen_for(app.state, app.snap)
    assert "pm:PM-001" in [w["k"] for w in un["watch"]]
    _, _, html = req("GET", "/unseen")
    assert "料號 PM-001" in html
    # 機型頁有關注料號、品牌、技術的按鈕
    _, _, html = req("GET", "/model?k=" + quote(A.key, safe=""))
    assert "取消關注料號 PM-001" in html and "關注品牌 ZetaBrand" in html and "關注技術 OLED" in html
    # 取消
    req("POST", "/watch/target", {"type": "pm", "val": "PM-001", "on": "0"})
    assert "pm:PM-001" not in app.state.watches() and "pm:PM-001" not in app.state.watch_prefs()["types"]
    assert "wt=bad" in req("POST", "/watch/target", {"type": "pm", "val": "NOT-EXIST"})[1]


# ---------------------------------------------------------------- I18 存下的條件 × 新機
def test_i18_home_embeds_new_models(site):
    app, req = site
    app.snap = snap_of([A, B, N])
    _, _, html = req("GET", "/")
    blob = html.split('<script id="newmodels" type="application/json">')[1].split("</script>")[0]
    keys = [r["k"] for r in json.loads(blob)]
    assert keys == [N.key]  # 只有近 7 天第一次看到的
    assert '<div id="watch-alerts" class="notice" hidden></div>' in html
    app.snap = snap_of([A, B])
    _, _, html = req("GET", "/")
    assert '<script id="newmodels" type="application/json">[]</script>' in html
    js = APP_JS.read_text(encoding="utf-8")
    assert "function savedMatch(" in js and "localStorage.getItem('di-saved'" in js and "$('#watch-alerts')" in js


@pytest.mark.skipif(not shutil.which("node"), reason="沒有 node")
def test_i18_saved_match_rules():
    js = APP_JS.read_text(encoding="utf-8")
    rm = js[js.index("function resMatcher("):js.index("return {n:n,hit:hit}}") + len("return {n:n,hit:hit}}")]
    sm = js[js.index("function savedMatch("):js.index("\n(function(){var nm=")]
    row = web.model_row(N)
    cases = {"?fb=Kappa&ft=OLED": True, "?fb=Omicron": False, "?q=nova&fsdr=450": True, "?fsdr=600": False,
             "?fc=A&s=lu&d=1": True, "?fd1=2000-01-01&fs1=13&fs2=15": True, "?q=nothing-like-this": False}
    script = rm + "\n" + sm + "\nvar RM=resMatcher([]);var r=" + json.dumps(row) + ";var c=" + json.dumps(list(cases)) + \
        ";console.log(JSON.stringify(c.map(function(q){return savedMatch(r,q,RM)})))"
    out = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    assert json.loads(out.stdout) == list(cases.values())


# ---------------------------------------------------------------- I19 門檻
def test_i19_threshold(site):
    app, req = site
    app.state.set_watch(A.key, web.watch_snapshot(A))
    app.snap = snap_of([changed(A, 430), B])
    w = web.watch_items(app.snap, app.state.watches(), app.state.watch_prefs())[0]
    assert [c["label"] for c in w["changes"]] == ["SDR 亮度"]  # 沒設門檻：任何不同都算
    req("POST", "/watch/prefs", {"key": A.key, "group": "", "thr_sdr": "50", "thr_hz": "", "back": "/"})
    assert app.state.watch_prefs()["thr"][A.key] == {"sdr": 50.0}
    w = web.watch_items(app.snap, app.state.watches(), app.state.watch_prefs())[0]
    assert w["changes"] == []
    assert web.unseen_for(app.state, app.snap)["watch"] == []
    app.snap = snap_of([changed(A, 460), B])
    w = web.watch_items(app.snap, app.state.watches(), app.state.watch_prefs())[0]
    assert [c["label"] for c in w["changes"]] == ["SDR 亮度"]
    _, _, html = req("GET", "/")
    assert "SDR 門檻 50 nits" in html and "有變動 1" in html
    # 清掉門檻
    req("POST", "/watch/prefs", {"key": A.key, "group": "", "thr_sdr": "", "thr_hz": ""})
    assert A.key not in app.state.watch_prefs()["thr"]
    assert web.over_thr("SDR 亮度", "", "400", {"SDR 亮度": 50.0})  # 從沒有到有：照樣算變動


# ---------------------------------------------------------------- I20 靜音品牌
def test_i20_mute_and_unmute(site):
    app, req = site
    before = json.dumps(app.snap.market, ensure_ascii=False) + json.dumps(app.snap.signals, ensure_ascii=False)
    _, _, html = req("GET", "/")
    assert "ZetaBrand 虛構訊號甲" in html and "Omicron 虛構訊號乙" in html
    st, loc, _ = req("POST", "/watch/mute", {"brand": "ZetaBrand", "on": "1", "back": "/#mute"})
    assert st == 303 and loc == "/?wm=on#mute"
    assert json.loads((app.state.root / "muted_brands.json").read_text(encoding="utf-8")) == ["ZetaBrand"]
    _, _, html = req("GET", "/")
    assert "ZetaBrand 虛構訊號甲" not in html and "Omicron 虛構訊號乙" in html and "與品牌無關的虛構訊號丙" in html
    assert "取消靜音" in html
    un = web.unseen_for(app.state, app.snap)
    assert [g["key"] for g in un["signals"]] == ["tech:Foo:2026-W52"]
    _, _, html = req("GET", "/unseen")
    assert "第一次看到 ZetaBrand 用 FabX 的面板" not in html and "已靜音品牌：ZetaBrand" in html
    r = signals.query(web.mute_signals(app.snap.market, app.state.muted_brands()), {"days": "0"})
    assert [s["id"] for s in r["items"]] == [2, 3]
    # 原始資料不變
    assert json.dumps(app.snap.market, ensure_ascii=False) + json.dumps(app.snap.signals, ensure_ascii=False) == before
    req("POST", "/watch/mute", {"brand": "ZetaBrand", "on": "0", "back": "/#mute"})
    assert app.state.muted_brands() == []
    _, _, html = req("GET", "/")
    assert "ZetaBrand 虛構訊號甲" in html
    assert len(web.unseen_for(app.state, app.snap)["signals"]) == 2
    # 站外的 back 不收
    assert req("POST", "/watch/mute", {"brand": "X", "on": "0", "back": "//evil.example"})[1].startswith("/?")
