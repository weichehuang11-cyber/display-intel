"""panel-radar Wave 2A（124／152／I58／159／158）：面板料號對照、料號反查與時間線、同系列前後代。

不需網路與金鑰；資料全是虛構的，資料庫建在 pytest 的暫存目錄，不碰 data/panel-radar.sqlite。
"""

import threading
import urllib.error
import urllib.request
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from panel_radar import verify, web
from panel_radar.db import DB
from panel_radar.schema import Confidence, Extraction, PanelRecord, PanelSpec, RawArticle


def _dt(s):
    return datetime.fromisoformat(s).replace(tzinfo=timezone.utc)


def _rec(key, brand, model, conf="B", fs="2026-01-01", **spec):
    r = PanelRecord(key=key, spec=PanelSpec(brand=brand, model=model, **spec), confidence=Confidence(conf),
                    source_url="https://example.com", source_name="S", first_seen=_dt(fs), last_updated=_dt(fs))
    return r


def demo():
    recs = [
        _rec("nova25", "Nova", "Book 14 (2025)", fs="2025-01-10", size_inch=14, panel_tech="OLED", res_w=2880, res_h=1800,
             panel_model="ATNA40YK07-0", panel_maker="Samsung Display", sdr_nits=400, refresh_hz=60, dci_p3_pct=100),
        _rec("nova26a", "Nova", "Book 14 (2026)", fs="2026-01-08", size_inch=14, panel_tech="OLED", res_w=2880, res_h=1800,
             panel_model="ATNA40YK20-0", panel_maker="Samsung Display", sdr_nits=500, refresh_hz=120, dci_p3_pct=100,
             hdr_peak_nits=1000),
        _rec("nova26b", "Nova", "Book 14 (2026)", fs="2026-01-08", size_inch=14, panel_tech="IPS LCD", res_w=1920, res_h=1200,
             panel_model="NE140WUM-N6G", panel_maker="BOE", sdr_nits=400, refresh_hz=120),
        _rec("orbit", "Orbit", "Slim 16", fs="2026-03-01", size_inch=16, panel_tech="OLED", panel_model="atna40yk20 0"),
        _rec("rho", "Rho", "Tab 12", size_inch=12, panel_tech="OLED", panel_model="ATNA40YK20-0"),
        _rec("ghost", "Ghost", "Hidden 14", conf="E", panel_model="ATNA40YK20-0"),
        _rec("pulse", "Pulse", "Air 13 2026", size_inch=13, panel_tech="IPS LCD", sdr_nits=300),
        _rec("quill", "Quill", "Pro", size_inch=15, panel_tech="OLED", panel_model="BOE0DA7"),
        _rec("vega3", "Vega", "X1 Gen 3", size_inch=14, panel_tech="IPS LCD", sdr_nits=400, refresh_hz=60),
        _rec("vega5", "Vega", "X1 Gen 5", size_inch=14, panel_tech="OLED", sdr_nits=500),
    ]
    recs[4].first_seen = None  # Rho：沒有日期，頁面要標「日期待補」
    recs[4].last_updated = None
    by = {r.key: r for r in recs}
    events = {"orbit": [{"at": "2026-02-15 10:00", "iso": "2026-02-15T02:00:00+00:00",
                         "raw": {"panel_model": [None, "atna40yk20 0"]}}]}
    return by, events


@pytest.fixture
def snap():
    by, events = demo()
    return SimpleNamespace(records=by, events=events)


# ---------------------------------------------------------------- 料號正規化

def test_norm_panel_ignores_case_space_hyphen():
    assert web.norm_panel("ATNA40YK20-0") == web.norm_panel("atna40yk20 0") == web.norm_panel("ＡＴＮＡ40YK20－0") == "ATNA40YK200"
    assert web.norm_panel(None) == "" and web.norm_panel("  ") == ""
    assert web.panel_kind("BOE0DA7")["kind"] == "edid" and "EDID 識別碼" in web.panel_kind("BOE0DA7")["note"]
    assert web.panel_kind("LEN140WQ+")["kind"] == "vendor"
    assert web.panel_kind("ATNA40YK20-0")["kind"] == "part" and "Samsung Display" in web.panel_kind("ATNA40YK20-0")["note"]


# ---------------------------------------------------------------- 124 同機型不同面板料號對照

def test_124_options_side_by_side_marks_diff(snap):
    o = web.panel_options(snap, snap.records["nova26a"])
    assert not o["only_one"] and [c["k"] for c in o["cols"]] == ["nova26a", "nova26b"] and o["cols"][0]["me"]
    rows = {r["f"]: r for r in o["rows"]}
    assert rows["panel_model"]["vals"] == ["ATNA40YK20-0", "NE140WUM-N6G"] and rows["panel_model"]["diff"]
    assert rows["panel_tech"]["diff"] and rows["sdr_nits"]["diff"] and rows["_res"]["diff"]
    assert not rows["refresh_hz"]["diff"] and not rows["size_inch"]["diff"]
    # DCI-P3 只有一款有：不算「不同」、標部分未知，不猜另一款
    assert not rows["dci_p3_pct"]["diff"] and rows["dci_p3_pct"]["partial"] and rows["dci_p3_pct"]["vals"][1] == ""
    assert o["ndiff"] == sum(1 for r in o["rows"] if r["diff"])


def test_124_only_one_option(snap):
    o = web.panel_options(snap, snap.records["pulse"])
    assert o["only_one"] and len(o["cols"]) == 1


# ---------------------------------------------------------------- 152／I58 料號反查與時間線

def test_152_I58_usage_lists_models_in_time_order(snap):
    u = web.panel_usage(snap, "atna40yk20-0")
    keys = [r["k"] for r in u["rows"]]
    assert keys == ["nova26a", "orbit", "rho"]  # E（Ghost）不列；有日期的依時間，沒日期的排最後
    by = {r["k"]: r for r in u["rows"]}
    assert by["nova26a"]["date"] == "2026-01-08" and by["nova26a"]["since"] == ""
    assert by["orbit"]["date"] == "2026-02-15" and by["orbit"]["since"] == "2026-02-15"  # 事件時間優先於第一次看到
    assert by["rho"]["date"] == "" and by["rho"]["lu"] == ""
    assert u["models"] == 3 and set(u["spellings"]) == {"ATNA40YK20-0", "atna40yk20 0"}


def test_152_unknown_panel_returns_empty(snap):
    assert web.panel_usage(snap, "ZZZ999")["rows"] == []
    assert web.panel_usage(snap, "")["rows"] == []


# ---------------------------------------------------------------- 159 規格升級幅度

def test_series_of_rule():
    by, _ = demo()
    s = web.series_of(by["nova26a"])
    assert s["gen"] == 2026 and s["kind"] == "year" and s["name"] == "Book 14" and s["label"] == "2026 款"
    assert web.series_of(by["nova25"])["key"] == s["key"]
    assert web.series_of(by["vega3"])["gen"] == 3 and web.series_of(by["vega3"])["label"] == "第 3 代"
    assert web.series_of(by["quill"]) is None and web.series_of(by["orbit"]) is None  # 名稱看不出世代


def test_159_delta_and_missing_not_estimated(snap):
    rows = {r["label"]: r for r in web.gen_delta(snap.records["nova25"], snap.records["nova26a"])}
    assert rows["SDR 亮度"]["d"] == "+100 nits（+25%）" and rows["SDR 亮度"]["cls"] == "up"
    assert rows["刷新率"]["d"] == "+60 Hz（+100%）"
    assert rows["DCI-P3"]["d"] == "相同"
    assert rows["HDR 峰值亮度"]["d"] == "資料不足" and rows["HDR 峰值亮度"]["old"] == ""  # 舊款沒有 HDR：不估算
    assert rows["面板料號"]["d"] == "改變" and rows["面板技術"]["d"] == "相同"
    assert "PWM 頻率" not in rows  # 兩邊都沒有的不列


# ---------------------------------------------------------------- 158 今年與去年同系列

def test_158_pairs_and_missing_generation(snap):
    s = web.series_compare(snap, snap.records["nova26a"])
    assert len(s["pairs"]) == 1 and s["pairs"][0]["old"].key == "nova25" and s["pairs"][0]["title"] == "2025 款 → 2026 款"
    assert any("缺少下一代（2027 款）" in m for m in s["missing"])
    s = web.series_compare(snap, snap.records["nova26b"])  # 2026 LCD 選配也配到 2025（同系列只有一款 2025）
    assert s["pairs"][0]["old"].key == "nova25"
    s = web.series_compare(snap, snap.records["pulse"])
    assert s["pairs"] == [] and any("缺少上一代（2025 款）" in m for m in s["missing"])
    s = web.series_compare(snap, snap.records["quill"])
    assert s["me"] is None and s["pairs"] == []
    s = web.series_compare(snap, snap.records["vega5"])
    assert s["pairs"][0]["old"].key == "vega3" and s["pairs"][0]["gap"] == "中間缺 第 4 代"


def test_158_compare_series_only_for_two_generations(snap):
    r = snap.records
    c = web.compare_series([r["nova26a"], r["nova25"]])
    assert c["old_label"] == "2025 款" and c["new_label"] == "2026 款"
    assert web.compare_series([r["nova26a"], r["nova26b"]]) is None  # 同一代
    assert web.compare_series([r["nova26a"], r["orbit"]]) is None  # 不同系列
    assert web.compare_series([r["nova25"]]) is None


# ---------------------------------------------------------------- 網頁（暫存資料庫＋本機 HTTP）

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def _get(url, cookie="", data=None):
    op = urllib.request.build_opener(_NoRedirect)
    try:
        r = op.open(urllib.request.Request(url, data=data, headers={"Cookie": cookie} if cookie else {}), timeout=20)
        return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


@pytest.fixture
def site(tmp_path):
    db = DB(tmp_path / "panel-radar.sqlite")
    a = RawArticle(url="https://example.com/x", title="Demo X laptop", source="S", source_type="official",
                   content="Demo X has a 14-inch OLED panel.", published=datetime.now(timezone.utc))
    verify.ingest(db, [(a, Extraction(relevant=True, panels=[PanelSpec(brand="Demo", model="X", size_inch=14,
                                                                       panel_tech="OLED")]), [])])
    db.conn.commit()
    db.close()
    (tmp_path / "corr").mkdir()
    cfg = {"report": {"database": str(tmp_path / "panel-radar.sqlite"), "output_dir": str(tmp_path / "out")},
           "corrections_dir": str(tmp_path / "corr"), "corrections": [], "price": {}}
    app = web.App(web.Settings(repo_dir=tmp_path, state_dir=tmp_path / "state", password="demo pass 123",
                               cookie_secure=False), cfg)
    app.rebuild()
    by, events = demo()
    app.snap.records = by
    app.snap.events = events
    app.snap.rows = [web.model_row(r) for r in by.values() if r.confidence != Confidence.E]
    srv = ThreadingHTTPServer(("127.0.0.1", 0), web.make_handler(app))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    op = urllib.request.build_opener(_NoRedirect)
    try:
        op.open(urllib.request.Request(base + "/login", data=b"password=demo%20pass%20123"), timeout=20)
        cookie = ""
    except urllib.error.HTTPError as e:
        cookie = (e.headers.get("Set-Cookie") or "").split(";")[0]
    assert cookie
    yield base, cookie
    srv.shutdown()


def test_pages_model_panel_compare(site):
    base, c = site
    q = urllib.request.quote
    code, m = _get(base + "/model?k=nova26a", c)
    assert code == 200 and "同機型螢幕選配對照" in m and 'class="dmark">不同' in m and "部分未知" in m
    assert "/panel?p=ATNA40YK20-0" in m and "/panel?p=NE140WUM-N6G" in m and "無其他選配" not in m
    assert "2025 款 → 2026 款" in m and "+100 nits（+25%）" in m and "資料不足" in m and "缺少下一代（2027 款）" in m
    assert "同系列判斷" in m
    _, p = _get(base + "/model?k=pulse", c)
    assert 'id="opts-none"' in p and "無其他選配" in p and "缺少上一代（2025 款）" in p and "2025 款 → " not in p
    _, ql = _get(base + "/model?k=quill", c)
    assert 'id="series-none"' in ql and "不做前後代比較" in ql
    # 152／I58 料號頁
    code, pg = _get(base + "/panel?p=" + q("atna40yk20-0"), c)
    assert code == 200 and "Nova Book 14 (2026)" in pg and "Orbit Slim 16" in pg and "Rho Tab 12" in pg
    assert "Ghost" not in pg and "日期待補" in pg and "2026-02-15" in pg and "料號寫入" in pg
    assert pg.index("Nova Book 14 (2026)") < pg.index("Orbit Slim 16") < pg.index("Rho Tab 12")
    _, none = _get(base + "/panel?p=ZZZ999", c)
    assert 'id="panel-none"' in none and "查無使用這個料號的機型" in none
    code, empty = _get(base + "/panel", c)
    assert code == 200 and 'name="p"' in empty and "查無" not in empty
    _, edid = _get(base + "/panel?p=BOE0DA7", c)
    assert "EDID 識別碼" in edid and "Quill Pro" in edid
    # 158／159 比較頁：同系列兩代附差值；Wave 1 手機卡照舊
    code, cp = _get(base + "/compare?k=nova26a&k=nova25", c)
    assert code == 200 and "同系列兩代升級幅度（2025 款 → 2026 款）" in cp and "資料不足" in cp
    assert cp.count('class="card mcard"') == 2 and 'id="cmptable"' in cp
    _, cp2 = _get(base + "/compare?k=nova26a&k=nova26b", c)
    assert "同系列兩代升級幅度" not in cp2 and cp2.count('class="card mcard"') == 2
    # 沒登入不能看料號頁
    code, _ = _get(base + "/panel?p=ZZZ999")
    assert code in (302, 303, 401)
