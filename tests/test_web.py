"""NAS 網頁版（web.py）測試：不需網路。python -m pytest tests/test_web.py"""

import json
import subprocess
import threading
import time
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


def test_undo_mark_seen_seeall_and_withdraw(site):
    app, base, _ = site
    c = login(base, "correct%20horse")
    before = web.unseen(app.snap, app.state.seen())["count"]
    assert before > 0
    code, j = api(base, "/api/seen", c, {"all": True})
    assert j["ok"] and j["undo"] and web.unseen(app.snap, app.state.seen())["count"] == 0
    code, u = api(base, "/api/undo", c, {"id": j["undo"]})
    assert code == 200 and u["ok"] and "已復原" in u["message"]
    assert web.unseen(app.snap, app.state.seen())["count"] == before  # 全部回到沒看過
    # 同一個復原只能用一次；亂填的也不行
    assert api(base, "/api/undo", c, {"id": j["undo"]})[0] == 410
    assert api(base, "/api/undo", c, {"id": "nope"})[0] == 410
    # 單項：原本看過的紀錄保留原樣（不是被刪掉）
    app.state.mark_seen({"issue:2000-01-01": None})
    old = app.state.seen()["items"]["issue:2000-01-01"]
    _, j = api(base, "/api/seen", c, {"keys": ["issue:2000-01-01", "rec:x"]})
    api(base, "/api/undo", c, {"id": j["undo"]})
    items = app.state.seen()["items"]
    assert items["issue:2000-01-01"] == old and "rec:x" not in items
    # 撤回更正可以復原；存更正也可以復原（＝撤回）
    key = next(r["k"] for r in app.snap.rows if r["b"] == "Bolt")
    _, j = api(base, "/api/correct", c, {"key": key, "values": {"sdr_nits": "400"}, "note": "n"})
    assert j["undo"] and app.snap.records[key].spec.sdr_nits == 400
    _, w = api(base, "/api/withdraw", c, {"csv": j["csv"]})
    assert app.snap.records[key].spec.sdr_nits is None
    api(base, "/api/undo", c, {"id": w["undo"]})
    assert app.state.pending()[0]["status"] == "nas" and app.snap.records[key].spec.sdr_nits == 400
    api(base, "/api/undo", c, {"id": j["undo"]})
    assert app.state.pending()[0]["status"] == "withdrawn" and app.snap.records[key].spec.sdr_nits is None
    # 撤回已撤回的：沒有東西可復原
    assert api(base, "/api/withdraw", c, {"csv": j["csv"]})[1]["undo"] == ""


def test_undo_expires(site, monkeypatch):
    app, _, _ = site
    uid = app.state.push_undo("seen", {"rec:a": None}, "x")
    t = time.time()
    monkeypatch.setattr(web.time, "time", lambda: t + web.UNDO_SECONDS + 1)
    assert app.state.undo(uid)[0] is False
    for i in range(web.UNDO_KEEP + 5):  # 只留最近 UNDO_KEEP 個
        app.state.push_undo("seen", {}, str(i))
    assert len(app.state.undos) <= web.UNDO_KEEP


def test_home_top3_and_palette(site):
    app, base, _ = site
    c = login(base, "correct%20horse")
    d = app.snap.issues[0]["date"]
    top = web.issue_top3(app.snap, d)
    assert 1 <= len(top) <= 3 and top[0]["link"].startswith("/")
    assert any("最高刷新率" in t["title"] and "120Hz" in t["detail"] for t in top)
    assert len({t["link"] for t in top}) == len(top)  # 同一款不重複
    _, _, body = req(base + "/", headers={"Cookie": c})
    assert "本期 3 個重點" in body and "Foo 14 &lt;b&gt;" in body and "Foo 14 <b>" not in body
    assert web.issue_top3(app.snap, "1999-01-01") == []
    code, _, js = req(base + "/api/palette", headers={"Cookie": c})
    p = json.loads(js)
    assert code == 200 and {m[1] for m in p["models"]} >= {"Acme Foo 14 <b>", "Bolt Bar 16"} and p["issues"] == [d]
    assert req(base + "/api/palette")[0] == 303  # 沒登入不給
    _, _, page = req(base + "/search", headers={"Cookie": c})
    assert 'id="palbtn"' in page and 'id="toast"' in page


def test_compare_and_rank(site):
    app, base, _ = site
    c = login(base, "correct%20horse")
    ka = next(r["k"] for r in app.snap.rows if r["b"] == "Acme")
    kb = next(r["k"] for r in app.snap.rows if r["b"] == "Bolt")
    cmp = web.compare_table(app.snap, [ka, kb, "nope|x"])
    assert [r.key for r in cmp["recs"]] == [ka, kb] and cmp["missing"] == ["nope|x"]
    rows = {r["f"]: r for r in cmp["rows"]}
    assert rows["size_inch"]["best"] == set()  # 尺寸沒有好壞
    assert rows["refresh_hz"]["vals"] == ["120", ""] and rows["refresh_hz"]["diff"]
    assert rows["panel_tech"]["diff"] and "price" not in rows
    code, _, body = req(base + "/compare?k=" + urllib.request.quote(ka) + "&k=" + urllib.request.quote(kb), headers={"Cookie": c})
    assert code == 200 and "Foo 14 &lt;b&gt;" in body and "Foo 14 <b>" not in body and 'class="diff"' in body
    assert req(base + "/compare", headers={"Cookie": c})[0] == 200  # 沒選也能開
    # 最好的數值標出來（兩款都有值、不一樣）
    app.snap.records[kb].spec.refresh_hz = 165
    rows = {r["f"]: r for r in web.compare_table(app.snap, [ka, kb])["rows"]}
    assert rows["refresh_hz"]["best"] == {1}
    r = web.rank_rows(app.snap, "refresh_hz")
    assert [x["b"] for x in r] == ["Bolt", "Acme"] and r[0]["place"] == 1 and r[0]["v"] == "165"
    assert [x["b"] for x in web.rank_rows(app.snap, "refresh_hz", tech="OLED")] == ["Acme"]
    assert [x["b"] for x in web.rank_rows(app.snap, "refresh_hz", size="15")] == ["Bolt"]
    for qs in ["", "?f=sdr_nits&sz=13&t=LCD&d=1", "?f=evil&sz=zz&t=<x>"]:
        code, _, body = req(base + "/rank" + qs, headers={"Cookie": c})
        assert code == 200 and "<x>" not in body


def test_watchlist_changes_ack_and_undo(site):
    app, base, _ = site
    c = login(base, "correct%20horse")
    key = next(r["k"] for r in app.snap.rows if r["b"] == "Bolt")
    code, j = api(base, "/api/watch", c, {"key": key, "on": True})
    assert code == 200 and j["on"] and key in app.state.watches()
    assert api(base, "/api/watch", c, {"key": "nope", "on": True})[0] == 404
    _, _, body = req(base + "/", headers={"Cookie": c})
    assert "關注的機型" in body and "沒有新變動" in body
    # 規格變了 → 首頁、沒看過的都列出變動，計入數字
    app.snap.records[key].spec.sdr_nits = 450
    w = web.watch_items(app.snap, app.state.watches())
    assert w[0]["changes"] and any(ch["new"] == "450" for ch in w[0]["changes"])
    before = web.unseen(app.snap, app.state.seen(), app.state.watches())
    assert len(before["watch"]) == 1
    _, _, body = req(base + "/unseen", headers={"Cookie": c})
    assert "關注的機型有變動" in body and 'data-seen="watch:' in body
    # 知道了 → 不再列；復原 → 又列出來
    _, j = api(base, "/api/seen", c, {"keys": ["watch:" + key]})
    assert j["undo"] and not web.unseen(app.snap, app.state.seen(), app.state.watches())["watch"]
    api(base, "/api/undo", c, {"id": j["undo"]})
    app.snap.records[key].spec.sdr_nits = 450  # 復原會重建快照，測試用的改動要再放一次
    assert web.unseen(app.snap, app.state.seen(), app.state.watches())["watch"]
    # 打開機型頁也算看過
    req(base + "/model?k=" + urllib.request.quote(key), headers={"Cookie": c})
    assert not web.unseen(app.snap, app.state.seen(), app.state.watches())["watch"]
    # 取消關注可復原
    _, j = api(base, "/api/watch", c, {"key": key, "on": False})
    assert key not in app.state.watches()
    api(base, "/api/undo", c, {"id": j["undo"]})
    assert key in app.state.watches()
    # 紀錄消失 → 標「找不到了」，不會出錯
    app.state.set_watch("gone|x|14|oled|?", {"a": "1"})
    assert any(w["missing"] for w in web.watch_items(app.snap, app.state.watches()))
    assert req(base + "/", headers={"Cookie": c})[0] == 200


def test_analysis_page_survives_cross_table_without_strength(site, monkeypatch):
    app, base, _ = site
    c = login(base, "correct%20horse")
    real = web.analytics.cross_tables
    monkeypatch.setattr(web.analytics, "cross_tables", lambda cm: real(cm) + [{"title": "表面處理 × 面板廠", "base": 9, "insufficient": True}])
    app.rebuild()
    assert req(base + "/analysis", headers={"Cookie": c})[0] == 200


def test_field_timeline_points_and_spark():
    ev = [{"iso": "2026-12-02T00:00:00", "at": "2026-12-02 10:00", "raw": {"price": [1299, 1199], "panel_tech": ["IPS", "OLED"]}},
          {"iso": "2026-12-01T00:00:00", "at": "2026-12-01 10:00", "raw": {"price": [1399, 1299]}},
          {"iso": "2026-12-03T00:00:00", "at": "2026-12-03 10:00", "raw": {}}]
    t = web.field_timeline(ev)
    assert t[0]["f"] == "price"  # 價格排最前
    assert [p["v"] for p in t[0]["points"]] == ["1399", "1299", "1199"] and t[0]["points"][0]["at"] == "之前"
    assert t[0]["spark"] and t[0]["lo"] == "1199" and t[0]["hi"] == "1399"
    tech = next(x for x in t if x["f"] == "panel_tech")
    assert tech["spark"] == "" and [p["v"] for p in tech["points"]] == ["IPS", "OLED"]
    assert web.field_timeline([]) == []


def test_model_page_shows_timeline(site):
    app, base, _ = site
    c = login(base, "correct%20horse")
    key = next(r["k"] for r in app.snap.rows if r["b"] == "Bolt")
    app.snap.events[key] = [{"iso": "2026-12-01", "at": "2026-12-01 10:00", "kind": "規格更新", "sent": "", "changes": "SDR",
                            "tag": "", "src": "", "url": "", "raw": {"sdr_nits": [300, 400]}}]
    _, _, body = req(base + "/model?k=" + urllib.request.quote(key), headers={"Cookie": c})
    assert "規格與價格時間軸" in body and "<polyline" in body and "style=" not in body.split("規格與價格時間軸")[1].split("歷次變更")[0]


def test_charts_scatter_and_makers():
    rows = [{"k": f"k{i}", "b": "B", "m": f"M{i}", "t": "OLED" if i % 2 else "IPS LCD", "sdr": 300 + i * 50, "p3": 60 + i * 4,
             "mk": "Samsung Display" if i % 2 else "BOE"} for i in range(8)]
    rows.append({"k": "bad", "b": "B", "m": "X", "t": "OLED", "sdr": 9000, "p3": 100, "mk": ""})  # 不合理的不畫
    sc = web.chart_scatter(rows)
    assert sc["n"] == 8 and sc["oled"] == 4 and sc["lcd"] == 4
    assert all(web.CH_PAD - 1 <= float(p["x"]) <= web.CH_W and 0 <= float(p["y"]) <= web.CH_H for p in sc["pts"])
    assert web.chart_scatter(rows[:3])["pts"] == []  # 不到 5 款不畫
    mk = web.chart_makers(rows)
    assert [b["mk"] for b in mk["bars"]] == ["Samsung Display", "BOE"] or [b["mk"] for b in mk["bars"]] == ["BOE", "Samsung Display"]
    assert mk["total"] == 8 and {b["o"] + b["l"] for b in mk["bars"]} == {4}
    assert web.chart_makers([])["bars"] == []


def test_analysis_page_has_charts_without_inline_style(site):
    app, base, _ = site
    c = login(base, "correct%20horse")
    code, h, body = req(base + "/analysis", headers={"Cookie": c})
    assert code == 200 and 'id="charts"' in body and 'style="' not in body


def test_search_saved_filters_columns_and_shortcuts(site):
    import re
    _, base, _ = site
    c = login(base, "correct%20horse")
    _, _, page = req(base + "/search", headers={"Cookie": c})
    for i in ('id="fsave"', 'id="fcols"', 'id="saved"', 'id="colpick"'):
        assert i in page
    assert "style=" not in page.split("<main")[-1]  # CSP：不用 inline style
    _, _, js = req(base + "/static/app.js")
    assert "di-saved" in js and "di-cols" in js and "typing(e.target)" in js
    go = dict(re.findall(r"(\w):'(/[a-z]*)'", js.split("var GO=")[1].split(";")[0]))
    assert set(go) == set("hsiarcue")
    for p in go.values():  # 每個快捷鍵都指到存在的頁
        assert req(base + p, headers={"Cookie": c})[0] == 200, p


def test_redesign_nav_desktop_and_mobile_layouts(site):
    """12-25 改版 PR-A：桌機上方選單＋更多、手機下方分頁列分開排；首頁晨讀；怎麼用頁；每個導覽連結都能開。"""
    import re
    _, base, _ = site
    c = login(base, "correct%20horse")
    code, _, page = req(base + "/", headers={"Cookie": c})
    assert code == 200 and 'class="desk"' in page and 'class="tabbar"' in page and 'class="home-main"' in page
    assert "本週重點" in page and "本期 3 個重點" in page and page.count('id="palbtn"') == 1
    assert "style=" not in page.split("<main")[-1]
    hrefs = set(re.findall(r'<a href="(/[a-z]*)"', page.split('<header class="top">')[1].split("</header>")[0]))
    hrefs |= set(re.findall(r'<a href="(/[a-z]*)"', page.split('class="tabbar"')[1]))
    assert {"/", "/search", "/analysis", "/unseen", "/issues", "/rank", "/compare", "/corrections", "/howto", "/status"} <= hrefs
    for h in hrefs:
        assert req(base + h, headers={"Cookie": c})[0] == 200, h
    _, _, howto = req(base + "/howto", headers={"Cookie": c})
    assert "每天早上 2 分鐘" in howto and "每週 15 分鐘" in howto
    _, _, js = req(base + "/static/app.js")
    assert "'/howto'" in js and "details.more[open]" in js


def test_market_signals_page_filters_and_badges(site):
    """PR-B：/signals 列出面板廠、平台、產業與競品訊號，可依期間、類別、標籤、可信度、供應商、關鍵字篩選；名稱一律轉義。"""
    _, base, _ = site
    c = login(base, "correct%20horse")
    code, _, page = req(base + "/signals?days=0", headers={"Cookie": c})
    assert code == 200 and "市場訊號" in page and 'id="sigform"' in page and "style=" not in page.split("<main")[-1]
    assert 'class="tag conf c' in page and 'class="tag fresh' in page
    for qs in ["?cat=fab", "?cat=panel&days=7", "?conf=AB", "?tag=Panel", "?sup=BOE", "?q=%3Cx%3E", "?days=abc&cat=zzz&conf=<>"]:
        code, _, body = req(base + "/signals" + qs, headers={"Cookie": c})
        assert code == 200 and "<x>" not in body, qs
    _, _, home = req(base + "/", headers={"Cookie": c})
    assert "近 7 天訊號" in home and 'href="/signals"' in home


def test_signals_rules():
    from datetime import datetime, timedelta, timezone
    from display_intel import signals
    now = datetime(2026, 12, 25, 6, 0, tzinfo=timezone.utc)
    assert signals.tags_for("fab", "BOE B16 8.6 代 OLED 量產") == ["SupplyChain", "Panel"]
    assert signals.tags_for("industry", "") == ["Standard-Event"]
    assert signals.tags_for("x", "nothing here") == ["其他"]
    assert "Optical" in signals.tags_for("panel", "低反射 privacy 防窺") and "IC" in signals.tags_for("platform", "eDP 1.5 Panel Replay")
    assert signals.freshness(now - timedelta(hours=1), now)[0] == "今天"
    assert signals.freshness(now - timedelta(days=2), now)[0] == "3 天內"
    assert signals.freshness(now - timedelta(days=6), now)[0] == "本週"
    assert signals.freshness(now - timedelta(days=20), now)[0] == "較舊"
    items = [{"id": 1, "age": 2, "cat": "fab", "tags": ["SupplyChain"], "conf": "A", "supplier": "BOE", "x": "boe oled"},
             {"id": 2, "age": 40, "cat": "panel", "tags": ["Competitor-Product"], "conf": "D", "supplier": "", "x": "asus"}]
    assert signals.query(items, {})["total"] == 1  # 預設近 30 天
    assert signals.query(items, {"days": "0"})["total"] == 2
    assert signals.query(items, {"days": "0", "conf": "AB"})["total"] == 1
    assert signals.query(items, {"days": "0", "sup": "boe", "q": "OLED"})["total"] == 1
    assert signals.query(items, {"days": "99", "cat": "nope"})["args"] == {"cat": "", "conf": "", "tag": "", "days": 30, "sup": "", "q": ""}
    assert signals.recent_count(items, 7) == 1


def test_strategy_page_and_rules(site, tmp_path):
    """PR-C：/strategy 有 So What、趨勢雷達、取捨矩陣、供應商動態；取捨矩陣沒有 https 出處的列不顯示。"""
    from display_intel import strategy
    _, base, _ = site
    c = login(base, "correct%20horse")
    code, _, page = req(base + "/strategy", headers={"Cookie": c})
    assert code == 200 and "趨勢雷達" in page and "取捨矩陣" in page and "Tandem OLED" in page and "style=" not in page.split("<main")[-1]
    m = [{"id": 1, "age": 3, "cat": "fab", "supplier": "BOE", "src": "a.com", "url": "https://a.com/x", "iso": "2026-12-24", "date": "2026-12-24",
          "title": "BOE B16 量產", "x": "boe tandem oled 量產", "fab_status": "mass_production", "conf": "C", "brand": "", "brand_model": "", "link": ""},
         {"id": 2, "age": 5, "cat": "panel", "supplier": "", "src": "b.com", "url": "https://b.com/y", "iso": "2026-12-22", "date": "2026-12-22",
          "title": "新機：Dell XPS 14", "x": "dell xps 14 tandem oled", "fab_status": "", "conf": "B", "brand": "Dell", "brand_model": "k1", "link": "/model?k=k1"},
         {"id": 3, "age": 40, "cat": "platform", "supplier": "Intel", "src": "c.com", "url": "", "iso": "2026-11-15", "date": "2026-11-15",
          "title": "Intel Panel Replay", "x": "intel panel replay", "fab_status": "", "conf": "A", "brand": "", "brand_model": "", "link": ""}]
    st = strategy.build(m, {"axes": [], "rows": [], "note": ""})
    tandem = next(r for r in st["radar"] if r["name"] == "Tandem OLED")
    assert tandem["d30"] == 2 and tandem["prev30"] == 0 and tandem["stage"] == "量產" and tandem["brands"] == ["Dell"]
    edp = next(r for r in st["radar"] if r["name"].startswith("eDP"))
    assert edp["d30"] == 0 and edp["d90"] == 1 and edp["stage"] == "發表／早期"
    assert st["suppliers"][0]["name"] == "BOE" and st["suppliers"][0]["d30"] == 1
    assert 1 <= len(st["so_what"]) <= 5 and st["so_what"][0]["signal"].startswith("Tandem OLED")
    p = tmp_path / "t.yaml"
    p.write_text("axes: [功耗]\nrows:\n  - tech: LTPO\n    scores: {功耗: 較低}\n    sources: [https://x.org/a]\n  - tech: 沒出處\n    scores: {功耗: x}\n", encoding="utf-8")
    t = strategy.load_tradeoff(p)
    assert [r["tech"] for r in t["rows"]] == ["LTPO"] and t["rows"][0]["status"] == "待確認"
    assert strategy.load_tradeoff(tmp_path / "missing.yaml")["rows"] == []
    from pathlib import Path
    real = strategy.load_tradeoff(Path(__file__).resolve().parents[1] / "config" / "tradeoff.yaml")
    assert real["error"] is False and real["rows"] == []  # 草稿：沒有出處就不放


def test_innovation_room_store_pages_and_privacy(site):
    """PR-D：發想室卡片只存在 web-state（不進資料庫）；存、封存、匯入、匯出；出處只收站內路徑或 https；寫入前備份，留 20 份。"""
    from display_intel import innovation
    app, base, tmp = site
    c = login(base, "correct%20horse")
    code, j = api(base, "/api/innovation/save", c, {"title": "低反射 <x> OLED 給會議室", "pains": "反光\n反光\n開會看不清楚",
                                                    "enablers": ["CoE", "低反射膜"], "stage": "評估中", "feasibility": "中",
                                                    "sources": ["javascript:alert(1)", "/model?k=a", "http://x.com", "https://ok.org/a"],
                                                    "tags": ["會議"], "rfi": "反射率多少？"})
    assert code == 200 and j["ok"]
    cid = j["id"]
    card = app.inno.get(cid)
    assert card["pains"] == ["反光", "開會看不清楚"] and card["sources"] == ["/model?k=a", "https://ok.org/a"] and card["stage"] == "評估中"
    assert (tmp / "state" / "innovations.json").exists() and oct((tmp / "state" / "innovations.json").stat().st_mode)[-3:] == "600"
    import sqlite3
    db = sqlite3.connect(tmp / "intel.sqlite")
    assert "低反射" not in json.dumps(db.execute("SELECT * FROM events").fetchall(), ensure_ascii=False)  # 不進資料庫
    _, _, page = req(base + "/innovation", headers={"Cookie": c})
    assert "低反射 &lt;x&gt; OLED" in page and "<x>" not in page and "痛點 × 使能技術" in page and "style=" not in page.split("<main")[-1]
    assert api(base, "/api/innovation/save", c, {"title": ""})[0] == 400
    assert api(base, "/api/innovation/save", c, {"id": "nope", "title": "x"})[0] == 400
    code, j = api(base, "/api/innovation/archive", c, {"id": cid, "on": True})
    assert code == 200 and j["archived"] and cid not in req(base + "/innovation", headers={"Cookie": c})[2]
    assert cid in req(base + "/innovation?arch=1", headers={"Cookie": c})[2]
    code, h, body = req(base + "/innovation/export.csv", headers={"Cookie": c})
    assert code == 200 and "attachment" in h["Content-Disposition"] and "低反射" in body
    code, _, body = req(base + "/innovation/export.json", headers={"Cookie": c})
    exported = json.loads(body)
    code, j = api(base, "/api/innovation/import", c, {"cards": exported})
    assert code == 200 and j["replaced"] == 1 and j["added"] == 0
    assert api(base, "/api/innovation/import", c, {"cards": "nope"})[0] == 400
    code, _, body = req(base + "/innovation/new?from=javascript%3Aalert(1)&t=%3Cb%3E", headers={"Cookie": c})
    assert code == 200 and "javascript:" not in body and "<b>" not in body.split("<main")[-1]
    code, _, body = req(base + "/innovation/new?from=%2Fmodel%3Fk%3Da", headers={"Cookie": c})
    assert "/model?k=a" in body
    assert req(base + "/innovation/edit?id=zzz", headers={"Cookie": c})[0] == 404
    # 沒登入、沒有 X-DI 都不能寫
    assert req(base + "/api/innovation/save", data=b'{"title":"x"}', headers={"Content-Type": "application/json", "X-DI": "1",
                                                                         "Origin": base})[0] == 401
    for _ in range(25):
        app.inno.save({"title": "n"})
    assert len(list((tmp / "state" / "innovations-backup").glob("innovations-*.json"))) == innovation.KEEP_BACKUPS
    assert innovation.to_csv([innovation.clean({"title": "=cmd()"})]).splitlines()[1].startswith("'=cmd()")
    m = innovation.matrix([{"pains": ["a"], "enablers": ["x", "y"]}, {"pains": ["a"], "enablers": ["x"]}])
    assert m["cells"]["a"] == {"x": 2, "y": 1}


# ---------------------------------------------------------------- 12-25 外網改走 Cloudflare（Grok 改版 PR-E）

def _rsa_key():
    import random
    rnd = random.Random(20261225)

    def prime(bits):
        while True:
            p = rnd.getrandbits(bits) | (1 << bits - 1) | 1
            if all(pow(a, p - 1, p) == 1 for a in (2, 3, 5, 7, 11, 13, 17, 19, 23, 29, 31, 37)):
                return p
    e = 65537
    while True:
        p, q = prime(512), prime(512)
        phi = (p - 1) * (q - 1)
        if p != q and phi % e:
            return p * q, e, pow(e, -1, phi)


def _jwt(claims, n, d, kid="k1"):
    import base64
    import hashlib
    b = lambda x: base64.urlsafe_b64encode(x).rstrip(b"=").decode()
    h = b(json.dumps({"alg": "RS256", "kid": kid}).encode())
    p = b(json.dumps(claims).encode())
    k = (n.bit_length() + 7) // 8
    t = bytes.fromhex("3031300d060960864801650304020105000420") + hashlib.sha256(f"{h}.{p}".encode()).digest()
    em = b"\x00\x01" + b"\xff" * (k - len(t) - 3) + b"\x00" + t
    sig = pow(int.from_bytes(em, "big"), d, n).to_bytes(k, "big")
    return f"{h}.{p}.{b(sig)}"


def test_cloudflare_headers_only_make_rules_stricter(site, monkeypatch):
    from display_intel import cfaccess
    app, base, _ = site
    monkeypatch.delenv("WEB_EXTERNAL_PROXY", raising=False)
    # 沒設 WEB_EXTERNAL_PROXY，帶 Cloudflare 標頭也當外網：短密碼登不進去
    for hd in ({"CF-Connecting-IP": "203.0.113.5"}, {"Cf-Ray": "abc"}, {"Cf-Access-Jwt-Assertion": "x.y.z"}):
        _, h, _ = req(base + "/login", data=b"password=correct%20horse", headers=hd)
        assert "16" in urllib.request.unquote(h["Location"]) and "Set-Cookie" not in h, hd
    # 沒設 cloudflare 模式時不信 CF-Connecting-IP（假造 IP 躲不開鎖定）
    env = {}
    assert cfaccess.client_ip({"CF-Connecting-IP": "1.2.3.4", "X-Forwarded-For": "9.9.9.9"}, "127.0.0.1", env, "cloudflare") == "9.9.9.9"
    env = {"WEB_EXTERNAL_PROXY": "cloudflare"}
    assert cfaccess.client_ip({"CF-Connecting-IP": "1.2.3.4"}, "172.20.0.5", env, "cloudflare") == "1.2.3.4"
    assert cfaccess.client_ip({"CF-Connecting-IP": "not-an-ip", "X-Forwarded-For": "9.9.9.9"}, "p", env, "cloudflare") == "9.9.9.9"
    # cloudflared 容器的位址：標頭被拿掉也當外網；格式錯的網段略過
    env = {"WEB_EXTERNAL_PROXY": "cloudflare", "WEB_CLOUDFLARED_PEERS": "172.20.0.0/24, bad"}
    assert cfaccess.external_kind({}, "172.20.0.9", env) == "cloudflare"
    assert cfaccess.external_kind({}, "127.0.0.1", env) == ""
    assert cfaccess.external_kind({"Tailscale-Funnel-Request": "?1"}, "127.0.0.1", {}) == "funnel"
    # 外網（Cloudflare）照樣不能送到 GitHub，狀態頁寫 Cloudflare
    app.auth.pw_len = 20
    cf = {"CF-Connecting-IP": "203.0.113.5"}
    _, h, _ = req(base + "/login", data=b"password=correct%20horse", headers=cf)
    c = h["Set-Cookie"].split(";")[0]
    code, _, body = req(base + "/api/push", data=json.dumps({"csv": "x.csv"}).encode(),
                        headers={"Cookie": c, "X-DI": "1", "Content-Type": "application/json", **cf})
    assert code == 403 and "外網" in json.loads(body)["error"]
    _, _, page = req(base + "/status", headers={"Cookie": c, **cf})
    assert "外網（Cloudflare）" in page and "沒有設定" in page


def test_cloudflare_access_jwt_is_verified(site):
    import time as _t
    from display_intel import cfaccess
    app, base, _ = site
    n, e, d = _rsa_key()
    b = lambda i: __import__("base64").urlsafe_b64encode(i.to_bytes((i.bit_length() + 7) // 8, "big")).rstrip(b"=").decode()
    jwks = {"keys": [{"kty": "RSA", "kid": "k1", "n": b(n), "e": b(e)}]}
    team = "myteam.cloudflareaccess.com"
    app.access = cfaccess.AccessVerifier(team, "aud-123", fetch=lambda: jwks)
    good = {"aud": ["aud-123"], "iss": f"https://{team}", "exp": _t.time() + 600}
    tok = _jwt(good, n, d)
    assert app.access.check(tok) == (True, "")
    assert not app.access.check(_jwt(good | {"aud": ["other"]}, n, d))[0]
    assert not app.access.check(_jwt(good | {"iss": "https://evil.cloudflareaccess.com"}, n, d))[0]
    assert not app.access.check(_jwt(good | {"exp": _t.time() - 5}, n, d))[0]
    assert not app.access.check(_jwt(good, n, d, kid="nope"))[0]
    h, p, s = tok.split(".")
    assert not app.access.check(f"{h}.{p[:-2]}AA.{s}")[0]  # 改內容簽章就不對
    assert not app.access.check("")[0] and not app.access.check("a.b")[0]
    none_alg = __import__("base64").urlsafe_b64encode(b'{"alg":"none"}').rstrip(b"=").decode()
    assert not app.access.check(f"{none_alg}.{p}.")[0]
    # 網頁：外網（Cloudflare）沒帶 JWT 擋下；帶對的放行；家裡網路不需要
    cf = {"CF-Connecting-IP": "203.0.113.5"}
    code, _, body = req(base + "/login", headers=cf)
    assert code == 403 and "Cloudflare Access" in body
    assert req(base + "/login", headers=cf | {"Cf-Access-Jwt-Assertion": tok})[0] == 200
    assert req(base + "/login", headers=cf | {"Cookie": "CF_Authorization=" + tok})[0] == 200
    assert req(base + "/login")[0] == 200
    code, _, body = req(base + "/login", data=b"password=x", headers=cf)
    assert code == 403
    # 金鑰抓不到：一律擋
    def boom():
        raise OSError("offline")
    app.access = cfaccess.AccessVerifier(team, "aud-123", fetch=boom)
    assert not app.access.check(tok)[0]
    # 團隊網域不是 cloudflareaccess.com：一律擋（不會去抓別的網址）
    assert not cfaccess.AccessVerifier("evil.example.com", "aud", fetch=lambda: jwks).check(tok)[0]


def test_cloudflared_compose_keeps_secrets_apart():
    """PR-F：cloudflared 只在加上 docker-compose.cloudflare.yml 時才跑；權杖只在 web-secrets/cloudflared.env；不對外開埠。"""
    from pathlib import Path
    import yaml
    root = Path(__file__).resolve().parents[1]
    cf = yaml.safe_load((root / "nas/web/docker-compose.cloudflare.yml").read_text(encoding="utf-8"))
    base = yaml.safe_load((root / "nas/web/docker-compose.yml").read_text(encoding="utf-8"))
    assert "cloudflared" not in base["services"]
    c = cf["services"]["cloudflared"]
    assert c["env_file"] == "../../../web-secrets/cloudflared.env" and "ports" not in c and c["read_only"] is True
    assert "tunnel" in c["command"] and "--no-autoupdate" in c["command"] and c["cap_drop"] == ["ALL"]
    assert "ports" not in cf["services"]["web"]
    env = dict(x.split("=", 1) for x in cf["services"]["web"]["environment"])
    assert env["WEB_EXTERNAL_PROXY"] == "cloudflare"
    assert env["WEB_CLOUDFLARED_PEERS"] == c["networks"]["cfnet"]["ipv4_address"]
    doc = (root / "docs/外網-Cloudflare-逐步.md").read_text(encoding="utf-8")
    assert "2026-12-25" in doc and "http://web:8792" in doc and "路由器" in doc
    assert "TUNNEL_TOKEN=" in doc and "eyJ" not in doc  # 手冊裡沒有真的權杖
