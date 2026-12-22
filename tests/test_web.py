"""NAS 網頁版（web.py）測試：不需網路。python -m pytest tests/test_web.py"""

import json
import subprocess
import threading
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer

import pytest

from display_intel import verify, web
from display_intel.db import DB
from display_intel.schema import Extraction, PanelSpec, RawArticle


def art(title, body, url):
    return RawArticle(url=url, title=title, source="S", source_type="official", content=body,
                      published=datetime.now(timezone.utc))


def make_db(path):
    db = DB(path)
    a = art("Acme Foo 14 laptop", "Acme Foo 14 has a 14-inch OLED panel with 120Hz.", "https://example.com/foo")
    ex = Extraction(relevant=True, panels=[PanelSpec(brand="Acme", model="Foo 14 <b>", size_inch=14, panel_tech="OLED",
                                                     refresh_hz=120, evidence={"refresh_hz": "120Hz"})])
    verify.ingest(db, [(a, ex, [])])
    b = art("Bolt Bar 16 laptop", "Bolt Bar 16 laptop uses a 16-inch IPS LCD.", "https://example.com/bar")
    verify.ingest(db, [(b, Extraction(relevant=True, panels=[PanelSpec(brand="Bolt", model="Bar 16", size_inch=16,
                                                                       panel_tech="IPS LCD")]), [])])
    db.mark_reported([e["id"] for e in db.unreported_events()])
    db.conn.execute("UPDATE events SET reported_at = ?", ((datetime.now(timezone.utc) - timedelta(days=1)).isoformat(),))
    db.conn.commit()
    db.close()


@pytest.fixture
def site(tmp_path):
    make_db(tmp_path / "intel.sqlite")
    (tmp_path / "corr").mkdir()
    cfg = {"report": {"database": str(tmp_path / "intel.sqlite"), "output_dir": str(tmp_path / "out")},
           "corrections_dir": str(tmp_path / "corr"), "corrections": [], "price": {}}
    st = web.Settings(repo_dir=tmp_path, state_dir=tmp_path / "state", password="correct horse", cookie_secure=False)
    app = web.App(st, cfg)
    app.rebuild()
    srv = ThreadingHTTPServer(("127.0.0.1", 0), web.make_handler(app))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    yield app, base, tmp_path
    srv.shutdown()


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


opener = urllib.request.build_opener(NoRedirect)


def req(url, data=None, headers=None, method=None):
    r = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    try:
        resp = opener.open(r, timeout=20)
        return resp.status, dict(resp.headers), resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read().decode("utf-8", "replace")


def login(base, pw="correct horse"):
    code, h, _ = req(base + "/login", data=f"password={pw}".encode())
    assert code == 303
    return h.get("Set-Cookie", "").split(";")[0]


def api(base, path, cookie, obj, x=True):
    hd = {"Cookie": cookie, "Content-Type": "application/json"}
    if x:
        hd["X-DI"] = "1"
    code, _, body = req(base + path, data=json.dumps(obj).encode(), headers=hd)
    return code, json.loads(body)


def test_login_required_and_lockout(site):
    app, base, _ = site
    code, h, _ = req(base + "/")
    assert code == 303 and h["Location"] == "/login"
    assert req(base + "/healthz")[0] == 200
    v = json.loads(req(base + "/version.json")[2])
    assert v["version"] == web.WEB_VERSION
    for _ in range(5):
        _, h, _ = req(base + "/login", data=b"password=nope")
        assert "Set-Cookie" not in h
    _, h, _ = req(base + "/login", data=b"password=correct%20horse")
    assert "太多次" in urllib.request.unquote(h["Location"])  # 連錯 5 次後，對的密碼也要等
    app.auth.unlock_all()
    cookie = login(base, "correct%20horse")
    assert cookie.startswith("di_s=")
    code, h, body = req(base + "/", headers={"Cookie": cookie})
    assert code == 200 and "顯示器情報" in body
    assert "script-src 'self'" in h["Content-Security-Policy"] and h["X-Robots-Tag"].startswith("noindex")
    # 登出後 cookie 失效
    req(base + "/logout", headers={"Cookie": cookie})
    assert req(base + "/", headers={"Cookie": cookie})[0] == 303


def test_pages_escape_and_static(site):
    _, base, _ = site
    c = login(base, "correct%20horse")
    for p in ["/", "/search", "/issues", "/analysis", "/unseen", "/corrections", "/status"]:
        code, _, body = req(base + p, headers={"Cookie": c})
        assert code == 200, p
        assert "<b>\"" not in body and "Foo 14 <b>" not in body  # 機型名稱一律轉義
    _, _, body = req(base + "/issues", headers={"Cookie": c})
    d = body.split('href="/issue/')[1][:10]
    code, _, page = req(base + "/issue/" + d, headers={"Cookie": c})
    assert code == 200 and "Foo 14 &lt;b&gt;" in page and "/model?k=" in page
    assert req(base + "/static/app.js")[0] == 200
    assert req(base + "/static/../web.py")[0] == 404
    assert req(base + "/model?k=nope", headers={"Cookie": c})[0] == 404


def test_post_needs_session_and_header(site):
    _, base, _ = site
    c = login(base, "correct%20horse")
    assert api(base, "/api/seen", "", {"all": True})[0] == 401
    assert api(base, "/api/seen", c, {"all": True}, x=False)[0] == 403
    code, _, _ = req(base + "/api/seen", data=b"{}", headers={"Cookie": c, "X-DI": "1", "Origin": "https://evil.example"})
    assert code == 403


def test_unseen_and_mark_seen(site):
    app, base, _ = site
    c = login(base, "correct%20horse")
    un = web.unseen(app.snap, app.state.seen())
    assert {r["b"] for r in un["new"]} == {"Acme", "Bolt"} and len(un["issues"]) == 1
    key = next(r["k"] for r in un["new"] if r["b"] == "Acme")
    assert req(base + "/model?k=" + urllib.request.quote(key), headers={"Cookie": c})[0] == 200
    un = web.unseen(app.snap, app.state.seen())
    assert {r["b"] for r in un["new"]} == {"Bolt"}  # 看過的機型不再列
    d = un["issues"][0]["date"]
    req(base + "/issue/" + d, headers={"Cookie": c})
    un = web.unseen(app.snap, app.state.seen())
    assert not un["issues"] and not un["new"]  # 打開那一期＝那期的機型都看過
    assert api(base, "/api/seen", c, {"all": True})[1]["ok"]
    assert web.unseen(app.snap, app.state.seen())["count"] == 0


def test_signal_seen_again_when_value_moves(site):
    app, _, _ = site
    app.snap.signals = [web._signal("qt:x:OLED:2026 Q4", "季度趨勢", "t", "d", "/analysis", 10, 5)]
    assert len(web.unseen(app.snap, app.state.seen())["signals"]) == 1
    app.state.mark_seen({"sig:qt:x:OLED:2026 Q4": 10})
    assert not web.unseen(app.snap, app.state.seen())["signals"]
    app.snap.signals[0]["v"] = 16  # 又變了 6 個百分點（門檻 5）
    sig = web.unseen(app.snap, app.state.seen())["signals"]
    assert sig and sig[0]["again"]


def test_correction_saved_applied_and_validated(site):
    app, base, tmp = site
    c = login(base, "correct%20horse")
    key = next(r["k"] for r in app.snap.rows if r["b"] == "Bolt")
    code, j = api(base, "/api/correct", c, {"key": key, "values": {"sdr_nits": "=cmd()"}, "note": "x"})
    assert code == 400 and "不能以" in j["error"]
    code, j = api(base, "/api/correct", c, {"key": key, "values": {}, "note": "x"})
    assert code == 400
    code, j = api(base, "/api/correct", c, {"key": key, "values": {"sdr_nits": "400", "touch": "是"}, "note": "供應鏈 12/20"})
    assert code == 200 and j["ok"], j
    rec = app.snap.records[key]
    assert rec.spec.sdr_nits == 400 and rec.spec.touch is True and rec.source_of("sdr_nits").kind == "manual"
    # 原本的資料庫沒被改（只在 NAS 的檢視複本套用）
    orig = DB(tmp / "intel.sqlite")
    assert orig.get_panel(key).spec.sdr_nits is None
    orig.close()
    p = app.state.pending()[0]
    assert p["status"] == "nas" and "供應鏈 12/20" in p["csv_text"] and "比對尺寸" in p["csv_text"]
    code, _, body = req(base + "/corrections/" + p["csv"], headers={"Cookie": c})
    assert code == 200 and body.startswith("\ufeff品牌")
    # 沒有權杖不能送 GitHub，更正還是留在 NAS
    code, j = api(base, "/api/push", c, {"csv": p["csv"]})
    assert code == 502 and "WEB_GITHUB_TOKEN" in j["error"]
    # 檔案出現在 repo 的 corrections 資料夾後，不再重複套用；撤回後就不套用
    api(base, "/api/withdraw", c, {"csv": p["csv"]})
    assert app.snap.records[key].spec.sdr_nits is None


def test_correction_csv_drops_match_when_size_changes(site):
    app, _, _ = site
    rec = next(r for r in app.snap.records.values() if r.spec.brand == "Bolt")
    text, err = web.correction_csv(rec, {"size_inch": "16.1"}, False, "實機量測")
    assert not err and ",16.1," in text and ",16,,," not in text.splitlines()[1][:20]
    text, err = web.correction_csv(rec, {}, True, "不是筆電")
    assert not err and ",是," in text


def test_git_sync_detects_code_and_data(tmp_path):
    def g(cwd, *a):
        subprocess.run(["git", "-C", str(cwd), *a], check=True, capture_output=True)
    origin = tmp_path / "origin"
    origin.mkdir()
    g(origin, "init", "-q", "-b", "main")
    g(origin, "config", "user.email", "t@example.com")
    g(origin, "config", "user.name", "t")
    (origin / "data").mkdir()
    (origin / "src").mkdir()
    (origin / "data" / "intel.sqlite").write_text("1")
    (origin / "src" / "a.py").write_text("1")
    g(origin, "add", ".")
    g(origin, "commit", "-qm", "1")
    repo = tmp_path / "repo"
    subprocess.run(["git", "clone", "-q", f"file://{origin}", str(repo)], check=True)
    st = tmp_path / "state"
    assert web.git_sync(repo, st)["changed"] is False
    (origin / "data" / "intel.sqlite").write_text("2")
    g(origin, "commit", "-qam", "data")
    r = web.git_sync(repo, st)
    assert r["changed"] and not r["code_changed"] and (repo / "data" / "intel.sqlite").read_text() == "2"
    (origin / "src" / "a.py").write_text("2")
    g(origin, "commit", "-qam", "code")
    r = web.git_sync(repo, st)
    assert r["changed"] and r["code_changed"] and r["commit"] == web.git_head(repo)


def test_serve_refuses_without_password(tmp_path):
    st = web.Settings(repo_dir=tmp_path, state_dir=tmp_path / "s", password="")
    assert web.serve({"report": {"database": str(tmp_path / "x")}}, st) == 2


# ---------------------------------------------------------------- 12-22 徹底修好（display-intel-0013）


def test_old_model_key_redirects_to_current_record(site):
    app, base, _ = site
    c = login(base, "correct%20horse")
    cur = next(k for k in app.snap.records if k.startswith("bolt|"))
    old = "bolt|bar16|?|lcd|?"  # 歷期週報裡的舊 key（後來更正過尺寸）
    assert old not in app.snap.records
    code, h, _ = req(base + "/model?k=" + urllib.request.quote(old, safe=""), headers={"Cookie": c})
    assert code == 303 and h["Location"] == "/model?k=" + urllib.request.quote(cur, safe="")
    assert req(base + "/model?k=nobody%7Cnothing%7C14", headers={"Cookie": c})[0] == 404


def test_resolve_key_narrows_by_size():
    class R:
        def __init__(self, k):
            self.key, self.confidence = k, web.Confidence.C
    snap = type("S", (), {})()
    snap.records = {k: R(k) for k in ["acme|foo|14|oled|2880x1800", "acme|foo|16|oled|3200x2000", "acme|bar|14|lcd|?"]}
    assert web.resolve_key(snap, "acme|foo|16|lcd|?") == ["acme|foo|16|oled|3200x2000"]
    assert web.resolve_key(snap, "acme|foo|?|?|?") == ["acme|foo|14|oled|2880x1800", "acme|foo|16|oled|3200x2000"]
    assert web.resolve_key(snap, "acme") == []


def test_big_pages_are_gzipped_and_static_versioned(site):
    import gzip
    _, base, _ = site
    c = login(base, "correct%20horse")
    code, h, _ = req(base + "/search", headers={"Cookie": c})
    assert "Content-Encoding" not in h  # 沒說收 gzip 就不壓
    r = urllib.request.Request(base + "/search", headers={"Cookie": c, "Accept-Encoding": "gzip"})
    resp = opener.open(r, timeout=20)
    assert resp.headers["Content-Encoding"] == "gzip" and resp.headers["Vary"] == "Accept-Encoding"
    body = gzip.decompress(resp.read()).decode("utf-8")
    assert "查找機型" in body and 'src="/static/app.js?v=' in body and 'id="fcsv"' in body and 'id="fp1"' in body
    assert req(base + "/static/app.js?v=abc")[0] == 200


def test_case_only_source_conflict_is_hidden():
    rec = type("R", (), {})()
    rec.flags = ["來源數值不一致：model（Gram Book vs gram Book，bestbuy.com vs lg.com）",
                 "來源數值不一致：sdr_nits（400 vs 500，a.com vs b.com）", "其他提醒"]
    assert web.visible_flags(rec) == rec.flags[1:]


def test_trivial_cross_signals_dropped():
    an = {"cross_tables": [
        {"title": "品牌 × 處理器平台", "rname": "品牌", "cname": "處理器平台", "v": 0.9, "base": 200, "finding": "「Apple」的「Apple」占 100%"},
        {"title": "表面處理 × 面板廠", "rname": "表面處理", "cname": "面板廠", "v": 0.6, "base": 10, "finding": "x"},
        {"title": "長寬比 × 面板廠", "rname": "長寬比", "cname": "面板廠", "v": 0.5, "base": 80, "finding": "「其他」的「BOE」占 9%"},
        {"title": "刷新率 × 解析度", "rname": "刷新率", "cname": "解析度", "v": 0.5, "base": 80, "finding": "「60Hz」的「FHD 級」占 78%"}]}
    sig = [s for s in web.build_signals([], an, datetime.now(timezone.utc)) if s["kind"] == "交叉分析"]
    assert [s["title"].split("（")[0] for s in sig] == ["刷新率 × 解析度"]


def test_status_and_corrections_show_taipei_time(site):
    _, base, _ = site
    c = login(base, "correct%20horse")
    _, _, body = req(base + "/status", headers={"Cookie": c})
    assert " UTC" not in body and "（）" not in body and "WEB_GIT_SYNC=0" in body


# ---------------------------------------------------------------- 12-22 外網（Tailscale Funnel）加強（display-intel-0017）


def test_lockout_is_per_client_so_attacker_cannot_lock_owner(site):
    app, base, _ = site
    app.auth.pw_len = 20  # 外網要 16 字以上的密碼；這裡假裝夠長，才測得到鎖定
    bad = {"X-Forwarded-For": "203.0.113.9", "Tailscale-Funnel-Request": "?1"}
    for _ in range(5):
        req(base + "/login", data=b"password=nope", headers=bad)
    _, h, _ = req(base + "/login", data=b"password=correct%20horse", headers=bad)
    assert "太多次" in urllib.request.unquote(h["Location"])
    # 家裡（tailnet）的 Freddy 照樣登得進去
    code, h, _ = req(base + "/login", data=b"password=correct%20horse", headers={"X-Forwarded-For": "100.64.0.2"})
    assert code == 303 and h["Location"] == "/" and "di_s=" in h.get("Set-Cookie", "")


def test_external_login_needs_long_password_and_short_session(site):
    app, base, _ = site
    ext = {"X-Forwarded-For": "198.51.100.7", "Tailscale-Funnel-Request": "?1"}
    _, h, _ = req(base + "/login", data=b"password=correct%20horse", headers=ext)  # 13 字
    assert "16" in urllib.request.unquote(h["Location"]) and "Set-Cookie" not in h
    app.auth.pw_len = 20  # 假裝密碼夠長
    code, h, _ = req(base + "/login", data=b"password=correct%20horse", headers=ext)
    assert code == 303 and "Max-Age=604800" in h["Set-Cookie"]


def test_external_cannot_push_to_github(site):
    app, base, _ = site
    app.auth.pw_len = 20
    ext = {"X-Forwarded-For": "198.51.100.7", "Tailscale-Funnel-Request": "?1"}
    _, h, _ = req(base + "/login", data=b"password=correct%20horse", headers=ext)
    c = h["Set-Cookie"].split(";")[0]
    code, _, body = req(base + "/api/push", data=json.dumps({"csv": "x.csv"}).encode(),
                        headers={"Cookie": c, "X-DI": "1", "Content-Type": "application/json", **ext})
    assert code == 403 and "外網" in json.loads(body)["error"]
    _, _, page = req(base + "/status", headers={"Cookie": c, **ext})
    assert "外網（Tailscale Funnel）" in page


def test_external_global_pause_after_many_fails(site):
    app, base, _ = site
    app.auth.pw_len = 20
    for i in range(30):
        req(base + "/login", data=b"password=nope", headers={"X-Forwarded-For": f"192.0.2.{i}", "Tailscale-Funnel-Request": "?1"})
    _, h, _ = req(base + "/login", data=b"password=correct%20horse",
                  headers={"X-Forwarded-For": "192.0.2.200", "Tailscale-Funnel-Request": "?1"})
    assert "外網登入暫停" in urllib.request.unquote(h["Location"])
    code, h, _ = req(base + "/login", data=b"password=correct%20horse", headers={"X-Forwarded-For": "100.64.0.2"})
    assert code == 303 and h["Location"] == "/"
