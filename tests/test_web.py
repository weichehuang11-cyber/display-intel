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

from panel_radar import verify, web
from panel_radar.db import DB
from panel_radar.schema import Extraction, PanelSpec, RawArticle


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
    make_db(tmp_path / "panel-radar.sqlite")
    (tmp_path / "corr").mkdir()
    cfg = {"report": {"database": str(tmp_path / "panel-radar.sqlite"), "output_dir": str(tmp_path / "out")},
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
    headers = dict(headers or {})
    if data is not None and "Origin" not in headers and "Sec-Fetch-Site" not in headers:
        headers["Sec-Fetch-Site"] = "same-origin"  # 像瀏覽器一樣（DI-073：經過代理又兩個都沒有的會被擋）
    r = urllib.request.Request(url, data=data, headers=headers, method=method)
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
    code, h, body = req(base + "/login", data=b"password=correct%20horse")
    assert code == 401 and "太多次" in body and "Set-Cookie" not in h  # 連錯 5 次後，對的密碼也要等
    app.auth.unlock_all()
    cookie = login(base, "correct%20horse")
    assert cookie.startswith("di_s=")
    code, h, body = req(base + "/", headers={"Cookie": cookie})
    assert code == 200 and "面板雷達" in body
    assert "script-src 'self'" in h["Content-Security-Policy"] and h["X-Robots-Tag"].startswith("noindex")
    # GET /logout 不會登出（DI-098：同主機別的服務放一張圖片就能讓你登出），只給一個登出按鈕
    code, _, body = req(base + "/logout", headers={"Cookie": cookie})
    assert code == 200 and 'action="/logout"' in body
    assert req(base + "/", headers={"Cookie": cookie})[0] == 200
    # POST /logout 才登出，cookie 失效
    code, h, _ = req(base + "/logout", data=b"", headers={"Cookie": cookie})
    assert code == 303 and h["Location"] == "/login?e=out"
    assert req(base + "/", headers={"Cookie": cookie})[0] == 303
    # 登入頁只顯示固定訊息（DI-101）
    assert "已登出" in req(base + "/login?e=out")[2]
    assert "假的系統公告" not in req(base + "/login?e=" + urllib.request.quote("假的系統公告"))[2]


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
    orig = DB(tmp / "panel-radar.sqlite")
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
    (origin / "data" / "panel-radar.sqlite").write_text("1")
    (origin / "src" / "a.py").write_text("1")
    g(origin, "add", ".")
    g(origin, "commit", "-qm", "1")
    repo = tmp_path / "repo"
    subprocess.run(["git", "clone", "-q", f"file://{origin}", str(repo)], check=True)
    st = tmp_path / "state"
    assert web.git_sync(repo, st)["changed"] is False
    (origin / "data" / "panel-radar.sqlite").write_text("2")
    g(origin, "commit", "-qam", "data")
    r = web.git_sync(repo, st)
    assert r["changed"] and not r["code_changed"] and (repo / "data" / "panel-radar.sqlite").read_text() == "2"
    (origin / "src" / "a.py").write_text("2")
    g(origin, "commit", "-qam", "code")
    r = web.git_sync(repo, st)
    assert r["changed"] and r["code_changed"] and r["commit"] == web.git_head(repo)


def test_serve_refuses_without_password(tmp_path):
    st = web.Settings(repo_dir=tmp_path, state_dir=tmp_path / "s", password="")
    assert web.serve({"report": {"database": str(tmp_path / "x")}}, st) == 2


# ---------------------------------------------------------------- 12-22 徹底修好（panel-radar-0013）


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


# ---------------------------------------------------------------- 12-22 外網（Tailscale Funnel）加強（panel-radar-0017）


def test_lockout_is_per_client_so_attacker_cannot_lock_owner(site):
    app, base, _ = site
    app.auth.pw_len = 20  # 外網要 16 字以上的密碼；這裡假裝夠長，才測得到鎖定
    bad = {"X-Forwarded-For": "203.0.113.9", "Tailscale-Funnel-Request": "?1"}
    for _ in range(5):
        req(base + "/login", data=b"password=nope", headers=bad)
    _, h, body = req(base + "/login", data=b"password=correct%20horse", headers=bad)
    assert "太多次" in body
    # 家裡（tailnet）的 Freddy 照樣登得進去
    code, h, _ = req(base + "/login", data=b"password=correct%20horse", headers={"X-Forwarded-For": "100.64.0.2"})
    assert code == 303 and h["Location"] == "/" and "di_s=" in h.get("Set-Cookie", "")


def test_external_login_needs_long_password_and_short_session(site):
    app, base, _ = site
    ext = {"X-Forwarded-For": "198.51.100.7", "Tailscale-Funnel-Request": "?1"}
    _, h, body = req(base + "/login", data=b"password=correct%20horse", headers=ext)  # 13 字
    assert "16" in body and "Set-Cookie" not in h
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
    _, h, body = req(base + "/login", data=b"password=nope",
                     headers={"X-Forwarded-For": "192.0.2.200", "Tailscale-Funnel-Request": "?1"})
    _, h, body = req(base + "/login", data=b"password=correct%20horse",
                     headers={"X-Forwarded-For": "192.0.2.201", "Tailscale-Funnel-Request": "?1"})
    assert "外網登入限速" in body and "Set-Cookie" not in h  # DI-063：暫停時改成限速，剛剛那次用掉了這 10 秒的名額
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
    assert "<b>每天：</b>" in howto and "<b>每週：</b>" in howto  # DI-118：拿掉「2 分鐘」「15 分鐘」這類口號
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
    from panel_radar import signals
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
    assert signals.query(items, {})["total"] == 1  # 預設近 7 天（DI-112 起，以前 30 天）
    assert signals.query(items, {"days": "0"})["total"] == 2
    assert signals.query(items, {"days": "0", "conf": "AB"})["total"] == 1
    assert signals.query(items, {"days": "0", "sup": "boe", "q": "OLED"})["total"] == 1
    assert signals.query(items, {"days": "99", "cat": "nope"})["args"] == {"cat": "", "conf": "", "tag": "", "days": 7, "sup": "", "q": ""}
    assert signals.recent_count(items, 7) == 1


def test_strategy_page_and_rules(site, tmp_path):
    """PR-C：/strategy 有 So What、趨勢雷達、取捨矩陣、供應商動態；取捨矩陣沒有 https 出處的列不顯示。"""
    from panel_radar import strategy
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
    from panel_radar import innovation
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
    db = sqlite3.connect(tmp / "panel-radar.sqlite")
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


def test_contrast_ratio_parsing():
    """1.12.0：對比是文字欄位，排行前先轉成數字；∞、寫反、看不懂的不列。"""
    cr = web.contrast_ratio
    assert cr("1,000,000:1") == 1_000_000 and cr("1000000:1") == 1_000_000 and cr("1000:1") == 1000
    assert cr("1.000:1") == 1000 and cr("1.200:1") == 1200  # 歐式千分位
    assert cr("1,500：1") == 1500 and cr("700 : 1 (Typ.) ( Transmission )") == 700 and cr("700:1 typical") == 700
    assert cr("800") == 800 and cr(1500) == 1500
    for bad in ["∞:1", "1:1000", "", None, "高對比", 3.5, True]:
        assert cr(bad) is None, bad


def test_rank_contrast_and_delta_e(site):
    """1.12.0（清單 57、58）：排行榜可依對比（高到低）與色準 ΔE（越小越前面）排。"""
    app, base, _ = site
    c = login(base, "correct%20horse")
    ka = next(r["k"] for r in app.snap.rows if r["b"] == "Acme")
    kb = next(r["k"] for r in app.snap.rows if r["b"] == "Bolt")
    assert {"contrast", "delta_e"} <= {m[0] for m in web.RANK_METRICS}
    assert next(m for m in web.RANK_METRICS if m[0] == "contrast")[3] is True       # 對比越高越好
    assert next(m for m in web.RANK_METRICS if m[0] == "delta_e")[3] is False       # ΔE 越小越好
    assert "delta_e" in web.LOWER_BETTER
    app.snap.records[ka].spec.contrast, app.snap.records[kb].spec.contrast = "1,000,000:1", "1500:1"
    app.snap.records[ka].spec.delta_e, app.snap.records[kb].spec.delta_e = 1.47, 0.49
    r = web.rank_rows(app.snap, "contrast")
    assert [x["b"] for x in r] == ["Acme", "Bolt"] and r[0]["v"] == "1,000,000" and r[0]["unit"] == ":1"
    r = web.rank_rows(app.snap, "delta_e")
    assert [x["b"] for x in r] == ["Bolt", "Acme"] and r[0]["v"] == "0.49"
    app.snap.records[kb].spec.contrast = "∞:1"
    assert [x["b"] for x in web.rank_rows(app.snap, "contrast")] == ["Acme"]
    for f in ("contrast", "delta_e"):
        code, _, body = req(base + "/rank?f=" + f, headers={"Cookie": c})
        assert code == 200 and "<x>" not in body and f'value="{f}" selected' in body
    _, _, body = req(base + "/rank?f=contrast", headers={"Cookie": c})
    assert "<b>1,000,000</b>:1" in body


def test_batch_1226_search_table_shortcuts_recent_and_highlight(site):
    """1.12.0：第一欄固定（I25）、j／k 移動（I76）、最近搜尋（I34）、歷期搜尋標出符合的字（I45）。"""
    import re
    import shutil
    import subprocess
    _, base, _ = site
    c = login(base, "correct%20horse")
    _, _, css = req(base + "/static/app.css")
    sticky = css.split("#ftable th:first-child,#ftable td:first-child")[1].split("}")[0]
    assert "position:sticky" in sticky and "left:0" in sticky and "background:var(--card)" in sticky
    _, _, page = req(base + "/search", headers={"Cookie": c})
    assert 'id="recent"' in page and "j／k" in page and "style=" not in page.split("<main")[-1]
    _, _, js = req(base + "/static/app.js")
    # j／k 在快捷鍵處理裡，打字時不觸發（同一個 handler 先檢查 typing）
    handler = js.split("var GO=")[1].split("var dataEl=")[0]
    assert "e.key==='j'||e.key==='k'" in handler and "rowMove(" in handler and "typing(e.target)" in handler
    assert set(dict(re.findall(r"(\w):'(/[a-z]*)'", handler.split(";")[0]))) & {"j", "k"} == set()  # 不和 g 換頁衝突
    # 最近搜尋：localStorage di-recent、最多 10 筆、可清除
    assert "di-recent" in js and "RECENT_MAX=10" in js and "清除最近搜尋" in js
    # 標出符合的字：不用 innerHTML
    assert "function markWords" in js and "innerHTML" not in js and "markWords(el('a'" in js
    node = shutil.which("node")
    if node:  # 有 node 就實際跑一次 markRanges（合併重疊、不分大小寫）
        src = re.search(r"function markRanges\(.*?return out\}", js, re.S).group(0)
        prog = src + ";console.log(JSON.stringify([markRanges('OLED oled Samsung',['oled']),markRanges('abcabc',['abc','bca']),markRanges('x',[''])]))"
        out = subprocess.run([node, "-e", prog], capture_output=True, text=True, timeout=30)
        assert out.returncode == 0, out.stderr
        assert json.loads(out.stdout) == [[[0, 4], [5, 9]], [[0, 6]], []]
        assert subprocess.run([node, "--check", str(web.STATIC / "app.js")], capture_output=True, timeout=30).returncode == 0


INNO_HARNESS = r"""
var calls=[],alerts=[],nav={href:'',reloaded:0};
function mkEl(attrs){var h={};return {attrs:attrs||{},elements:[],files:null,
  getAttribute:function(k){return k in this.attrs?this.attrs[k]:null},
  addEventListener:function(t,f){h[t]=f},fire:function(t,e){return h[t](e||{preventDefault:function(){}})}}}
var form=mkEl({'data-id':''});form.elements=[{name:'title',value:'低反射 OLED'},{name:'tags',value:'會議室，OLED'},{name:'',value:'x'}];
var arch=mkEl({'data-id':'c1','data-on':'1'});
var imp=mkEl({});imp.files=[{size:10,text:function(){return Promise.resolve('[{"title":"a"}]')}}];
global.document={getElementById:function(id){return {innoform:form,innoimport:imp}[id]||null},
  querySelectorAll:function(s){return s==='button.innoarch'?[arch]:[]}};
global.window={alert:function(m){alerts.push(m)},confirm:function(){return true}};
global.location={reload:function(){nav.reloaded++},set href(v){nav.href=v},get href(){return nav.href}};
global.fetch=function(url,opt){calls.push([url,JSON.parse(opt.body),opt.headers['X-DI']]);var used=false;
  var body={'/api/innovation/save':{ok:true,id:'c9'},'/api/innovation/archive':{ok:true,archived:true},
            '/api/innovation/import':{ok:true,added:1,replaced:0,skipped:0}}[url];
  return Promise.resolve({status:200,json:function(){if(used)return Promise.reject(new TypeError('body used'));used=true;return Promise.resolve(body)}})};
eval(BLOCK);
form.fire('submit');arch.fire('click');imp.fire('change');
setTimeout(function(){console.log(JSON.stringify({calls:calls,alerts:alerts,href:nav.href,reloaded:nav.reloaded}))},50);
"""


def test_batch_1226b_innovation_js_top3_glossary_svg(site):
    """1.12.0 第二批：發想室按鈕真的會送出（post 在區塊外看不到、回應被讀兩次的錯）、
    本期重點關注的機型排前面（I2）、名詞解釋與縮寫（166、167）、圖表下載 SVG（140、178）。"""
    import shutil
    import subprocess
    app, base, _ = site
    c = login(base, "correct%20horse")
    _, _, js = req(base + "/static/app.js")
    block = js.split("// 發想室：")[1]
    # 12-29 瘦身：改用檔案開頭共用的 DI.post（在所有區塊之前定義，所以看得到），回應只讀一次
    assert js.index("var DI=(function(){") < js.index("// 發想室：")
    assert "var post=DI.post" in block and "r.json()}).then" not in block
    node = shutil.which("node")
    if node:  # 用假的 DOM 實際跑一次發想室區塊：存卡片、封存、匯入都要打到 API，而且不出錯
        di0 = js.index("var DI=(function(){")
        shared = js[di0:js.index("})();", di0) + 5]  # 共用 DI（$、$$、post）
        prog = "var BLOCK=" + json.dumps(shared + "\n(function(){" + block.split("(function(){", 1)[1]) + ";" + INNO_HARNESS
        out = subprocess.run([node, "-e", prog], capture_output=True, text=True, timeout=30)
        assert out.returncode == 0, out.stderr
        r = json.loads(out.stdout)
        assert [x[0] for x in r["calls"]] == ["/api/innovation/save", "/api/innovation/archive", "/api/innovation/import"]
        assert all(x[2] == "1" for x in r["calls"]) and r["calls"][0][1]["tags"] == ["會議室", "OLED"]
        assert r["calls"][1][1] == {"id": "c1", "on": True} and r["calls"][2][1] == {"cards": [{"title": "a"}]}
        assert r["href"] == "/innovation#c-c9" and r["reloaded"] == 2 and r["alerts"] == ["新增 1、覆蓋 0、略過 0"]
    # 同樣三個動作打真的 API（同來源＋X-DI）
    code, j = api(base, "/api/innovation/save", c, {"title": "測試卡", "tags": ["a"]})
    assert code == 200 and j["ok"]
    assert api(base, "/api/innovation/archive", c, {"id": j["id"], "on": True})[1]["archived"] is True
    assert api(base, "/api/innovation/archive", c, {"id": j["id"], "on": False})[1]["archived"] is False

    # I2：關注的機型排在本期重點最前面
    d = app.snap.issues[0]["date"]
    sec = app.snap.issue_by_date[d]["sections"]
    cards = [x for k in ("rumor_confirmed", "new", "updated") for x in sec.get(k) or []]
    plain = web.issue_top3(app.snap, d)
    assert not any(t["watch"] for t in plain)
    target = next((x for x in cards if x["key"] not in {t["link"].split("k=")[-1] for t in plain[:1]}), cards[-1])
    top = web.issue_top3(app.snap, d, {target["key"]: {}})
    assert top[0]["watch"] and top[0]["title"].startswith("關注的機型") and target["model"] in top[0]["title"]
    assert len(top) <= 3 and len({t["link"] for t in top}) == len(top)
    assert web.issue_top3(app.snap, d, {"沒有|這款": {}}) == plain
    app.state.set_watch(target["key"], web.watch_snapshot(app.snap.records[target["key"]]))
    try:
        _, _, body = req(base + "/", headers={"Cookie": c})
        assert '<span class="tag new">關注</span><a href="/model?k=' in body.split("本期 3 個重點")[1]
    finally:
        app.state.set_watch(target["key"], None)

    # 166、167：名詞解釋與縮寫在怎麼用頁
    code, _, page = req(base + "/howto", headers={"Cookie": c})
    assert code == 200 and 'id="glossary"' in page and 'id="abbrev"' in page and "style=" not in page.split("<main")[-1]
    assert page.count("<dt>") == len(web.GLOSSARY) >= 15 and page.count("<tr><td><b>") == len(web.ABBREV) >= 20
    assert "<dt>LTPO</dt>" in page and "Embedded DisplayPort" in page and "京東方" in page
    assert len({t for t, _ in web.GLOSSARY}) == len(web.GLOSSARY) and len({a for a, *_ in web.ABBREV}) == len(web.ABBREV)

    # 140、178：分析頁的圖旁邊有下載 SVG，按鈕指到存在的圖
    import re
    rows = [{"k": f"B|M{i}", "b": "B", "m": f"M{i}", "t": "OLED" if i % 2 else "IPS", "sdr": 300 + i * 50, "p3": 60 + i * 5,
             "mk": "BOE" if i % 2 else "AUO"} for i in range(6)]
    page = app.render("analysis.html", an=app.snap.analysis, sc=web.chart_scatter(rows), mkc=web.chart_makers(rows),
                      cu=web.analysis_custom(app.snap, {}),  # DI-071：正式路由一定會傳 cu
                      ch_w=web.CH_W, ch_h=web.CH_H, ch_pad=web.CH_PAD).decode("utf-8")
    fors = re.findall(r'class="small svgdl" data-for="([\w-]+)"', page)
    assert fors == ["ch-scatter", "ch-makers"] and all(f'<svg class="chart" id="{f}"' in page for f in fors)
    assert req(base + "/analysis", headers={"Cookie": c})[0] == 200
    assert "function svgText" in js and "image/svg+xml" in js and "setAttribute('style'" not in js
    if node:
        assert subprocess.run([node, "--check", str(web.STATIC / "app.js")], capture_output=True, timeout=30).returncode == 0


# ---------------------------------------------------------------- 1.13.0（清單 146、30、I85、161）

def _rec(key, brand, model, conf="C", price=None, cur="USD", lp=None, size=14, tech="OLED"):
    from panel_radar.schema import Confidence, PanelRecord
    now = datetime(2026, 12, 20, tzinfo=timezone.utc)
    return PanelRecord(key=key, spec=PanelSpec(brand=brand, model=model, size_inch=size, panel_tech=tech, price=price,
                                               price_currency=cur if price else None, launch_period=lp),
                       confidence=Confidence(conf), source_url="https://example.com", source_name="S",
                       first_seen=now, last_updated=now)


def _snap(recs, issues=()):
    from types import SimpleNamespace
    return SimpleNamespace(records={r.key: r for r in recs}, issues=list(issues), issue_by_date={})


def test_launch_range_month_and_quarter():
    """146：只認 YYYY-MM 與 YYYY Qn（Qn YYYY 也可）；只寫年份或看不懂的不列。"""
    from datetime import date
    assert web.launch_range("2026-03")[:2] == (date(2026, 3, 1), date(2026, 4, 1))
    assert web.launch_range("2026-12")[:2] == (date(2026, 12, 1), date(2027, 1, 1))
    assert web.launch_range("2027 Q1")[:2] == (date(2027, 1, 1), date(2027, 4, 1))
    assert web.launch_range("Q4 2026")[:2] == (date(2026, 10, 1), date(2027, 1, 1))
    assert web.launch_range("2026年5月")[2] == "2026-05"
    for bad in [None, "", "2026", "2026-13", "soon"]:
        assert web.launch_range(bad) is None, bad


def test_launch_ics_format_and_filtering():
    """146：.ics 是合法 iCalendar（CRLF、折行 ≤75 位元組、跳脫逗號分號），E 不列，D 標「傳聞」，UID 固定。"""
    recs = [_rec("a", "Acme", "Foo, 14; <b>", lp="2026-03"), _rec("b", "Bolt", "Bar", conf="D", lp="2026 Q3"),
            _rec("c", "Cee", "Gone", conf="E", lp="2026-05"), _rec("d", "Dee", "NoDate"),
            _rec("e", "Eee", "非常長的中文機型名稱" * 6, lp="2026-04")]
    t = web.launch_ics(_snap(recs), datetime(2026, 12, 26, tzinfo=timezone.utc))
    assert t.startswith("BEGIN:VCALENDAR\r\n") and t.endswith("END:VCALENDAR\r\n")
    assert t.count("BEGIN:VEVENT") == 3 and "Gone" not in t and "NoDate" not in t
    assert "SUMMARY:Acme Foo\\, 14\\; <b> 上市" in t
    assert "DTSTART;VALUE=DATE:20260301" in t and "DTEND;VALUE=DATE:20260401" in t
    assert "SUMMARY:傳聞：Bolt Bar 上市" in t and "DTEND;VALUE=DATE:20261001" in t
    for line in t.split("\r\n"):
        assert len(line.encode("utf-8")) <= 75, line
    unfolded = t.replace("\r\n ", "")
    assert ("非常長的中文機型名稱" * 6) in unfolded  # 折行沒有切壞中文字
    assert t.index("Acme") < t.index("Eee") < t.index("Bolt")  # 依上市時間排
    assert web.launch_ics(_snap(recs)).count("UID:") == 3
    assert t.split("UID:")[1][:24] == web.launch_ics(_snap(recs)).split("UID:")[1][:24]


def test_issues_feed_is_valid_atom_and_escaped():
    """30：Atom 訂閱是合法 XML、文字跳脫、連結是相對路徑（不讀 Host 標頭）、最多 FEED_MAX 期。"""
    import xml.etree.ElementTree as ET
    iss = [{"date": f"2026-12-{d:02d}", "counts": {"new": 2, "updated": 1, "rumor_confirmed": 0, "platform": 0, "fab": 1}}
           for d in range(25, 0, -1)]
    x = web.issues_feed(_snap([], iss))
    root = ET.fromstring(x.encode("utf-8"))
    ns = {"a": "http://www.w3.org/2005/Atom"}
    entries = root.findall("a:entry", ns)
    assert len(entries) == web.FEED_MAX
    assert entries[0].find("a:title", ns).text == "週報 2026-12-25"
    assert entries[0].find("a:link", ns).get("href") == "/issue/2026-12-25"
    assert "新機 2" in entries[0].find("a:summary", ns).text
    # DI-104（12-29）：Atom 規定每則都要有 updated；DI-082 改 id 時曾被註解吃掉
    assert all(e.find("a:updated", ns) is not None for e in entries)
    assert entries[0].find("a:updated", ns).text == "2026-12-25T22:00:00+08:00"
    one = web.issues_feed(_snap([], [{"date": "2026-12-13", "mail_date": "2026-12-14", "counts": {}}]))
    e1 = ET.fromstring(one.encode("utf-8")).find("a:entry", ns)
    assert e1.find("a:id", ns).text.endswith("issue-2026-12-14")  # 訂閱 id 不跟著改日期變
    assert e1.find("a:updated", ns).text == "2026-12-13T22:00:00+08:00"
    assert web._xml('<a href="x">&\x01') == "&lt;a href=&quot;x&quot;&gt;&amp;"
    assert ET.fromstring(web.issues_feed(_snap([], [])).encode("utf-8")).findall("a:entry", ns) == []


def test_health_line_plain_language():
    """I85：首頁健康一句話。正常、太久沒蒐集、多數來源出錯、AI 沒通過、NAS 同步失敗、沒有紀錄。"""
    now = datetime(2026, 12, 26, 12, tzinfo=timezone.utc)
    ok = {"iso": (now - timedelta(hours=10)).isoformat(),
          "stats": {"sources": {"A": 3, "B": 4, "C": 0}, "source_errors": {"C": True}, "llm_probe": {"m": "ok"}}}
    h = web.health_line(ok, {}, now)
    assert h["level"] == "ok" and h["text"].startswith("系統正常：最近一次蒐集是 不到 1 天前") and "1 個來源抓不到" in h["text"]
    h = web.health_line({**ok, "iso": (now - timedelta(days=5)).isoformat()}, {}, now)
    assert h["level"] == "warn" and "5 天沒有蒐集" in h["text"]
    h = web.health_line({**ok, "iso": (now - timedelta(days=9)).isoformat()}, {"error": "同步失敗"}, now)
    assert h["level"] == "bad" and "Actions" in h["text"] and "同步失敗" in h["text"]
    h = web.health_line({"iso": ok["iso"], "stats": {"sources": {"A": 0, "B": 0}, "source_errors": {"A": 1, "B": 1},
                                                      "llm_probe": {"m": "429"}}}, {}, now)
    assert h["level"] == "warn" and "2 個來源有 2 個抓不到" in h["text"] and "AI 檢查沒通過" in h["text"]
    assert web.health_line({}, {}, now)["level"] == "warn"
    assert web.health_line({"iso": "壞掉"}, {}, now)["level"] == "warn"
    assert web._run_stats('{"sources": {"A": 1}, "source_errors": {"A": "長錯誤訊息 url"}, "x": 1}') == \
        {"sources": {"A": 1}, "source_errors": {"A": True}}
    assert web._run_stats("not json") == {} and web._run_stats("[1]") == {}


def test_price_peers_same_band():
    """161：±15% 同價位、不含 D／E、不含同機型其他選配、同機型只列一次、價差小的在前；沒價格回傳空。"""
    recs = [_rec("me", "Acme", "Foo", price=1000), _rec("me2", "Acme", "Foo", price=1010, size=16),
            _rec("p1", "Bolt", "Bar", price=1050), _rec("p1b", "Bolt", "Bar", price=1100, size=16),
            _rec("p2", "Cee", "Cat", price=900), _rec("far", "Dee", "Dog", price=1300),
            _rec("rum", "Eee", "Eel", conf="D", price=1000), _rec("none", "Fee", "Fox")]
    s = _snap(recs)
    got = web.price_peers(s, "me")
    assert [r["k"] for r in got] == ["p1", "p2"]
    assert got[0]["diff"] == "貴 US$50" and got[1]["diff"] == "便宜 US$100"
    assert web.price_peers(s, "none") == [] and web.price_peers(s, "missing") == []


def test_v113_routes(site):
    """146、30、I85、161：新網址要登入；home 有健康一句話；機型頁有同價位競品。"""
    app, base, _ = site
    assert req(base + "/launches.ics")[0] == 303 and req(base + "/feed.xml")[0] == 303
    c = login(base, "correct%20horse")
    code, h, body = req(base + "/launches.ics", headers={"Cookie": c})
    assert code == 200 and h["Content-Type"].startswith("text/calendar") and "attachment" in h["Content-Disposition"]
    assert body.startswith("BEGIN:VCALENDAR")
    code, h, body = req(base + "/feed.xml", headers={"Cookie": c})
    assert code == 200 and "atom+xml" in h["Content-Type"] and "<entry>" in body and "/issue/" in body
    _, _, home = req(base + "/", headers={"Cookie": c})
    assert 'id="health"' in home
    _, _, iss = req(base + "/issues", headers={"Cookie": c})
    assert 'href="/feed.xml"' in iss
    _, _, how = req(base + "/howto", headers={"Cookie": c})
    assert 'href="/launches.ics"' in how
    keys = list(app.snap.records)
    for k in keys:
        app.snap.records[k].spec.price, app.snap.records[k].spec.price_currency = 1200, "USD"
    code, _, page = req(base + "/model?k=" + urllib.request.quote(keys[0], safe=""), headers={"Cookie": c})
    assert code == 200 and "同價位競品" in page and "同價" in page and "Foo 14 <b>" not in page


# ---------------------------------------------------------------- 1.14.0（清單 I79、I70、I83）

def test_v114_ui_copy_scroll(site):
    """I79 字級與密度、I70 表格複製成 Excel 格式、I83 回上一頁保留捲動位置：都只在瀏覽器，不送到 NAS。"""
    import re
    import shutil
    app, base, _ = site
    c = login(base, "correct%20horse")
    _, _, page = req(base + "/search", headers={"Cookie": c})
    foot = page.split("<footer")[1].split("</footer>")[0]
    sets = re.findall(r'class="small uiset" data-k="(\w+)" data-v="(\w)"', foot)
    assert sets == [("fs", "s"), ("fs", "m"), ("fs", "l"), ("dn", "n"), ("dn", "d")]
    assert "style=" not in page.split("<main")[-1]
    _, _, css = req(base + "/static/app.css")
    for sel in ("html.fs-s", "html.fs-l", "html.dense table.data td", ".tcopy", ".offscreen"):
        assert sel in css
    _, _, js = req(base + "/static/app.js")
    assert "di-ui" in js and "di-scroll" in js and "SCROLL_MAX=30" in js and "複製表格" in js
    assert "innerHTML" not in js and "setAttribute('style'" not in js
    # 都不打 NAS 的 API
    blk = js.split("// ---------- 字級與密度")[1].split("// ---------- 立即更新")[0]
    assert "post(" not in blk and "fetch(" not in blk
    node = shutil.which("node")
    if node:
        assert subprocess.run([node, "--check", str(web.STATIC / "app.js")], capture_output=True, timeout=30).returncode == 0
        fns = [re.search(r"function %s\(.*?\n" % n, js).group(0) for n in ("tsvCell", "tsvJoin", "uiClasses")]
        fns.append(re.search(r"function scrollPut\(.*?return m\}", js, re.S).group(0))
        prog = "var SCROLL_MAX=30;" + "".join(fns) + r"""
var m={};for(var i=0;i<35;i++)m=scrollPut(m,'/p'+i,100+i);
var m2=scrollPut(m,'/p34',0);
console.log(JSON.stringify({
  tsv:tsvJoin([['品牌','機型'],['=1+1','a\tb\nc'],['  x  ',null],['-5',' @x']]),
  ui:[uiClasses({fs:'m',dn:'n'}),uiClasses({fs:'s',dn:'d'}),uiClasses({fs:'l',dn:'n'})],
  n:Object.keys(m).length,has0:'/p0' in m,has34:m['/p34'].y,gone:'/p34' in m2}))"""
        out = subprocess.run([node, "-e", prog], capture_output=True, text=True, timeout=30)
        assert out.returncode == 0, out.stderr
        r = json.loads(out.stdout)
        assert r["tsv"] == "品牌\t機型\r\n'=1+1\ta b c\r\nx\t\r\n'-5\t'@x"
        assert r["ui"] == [[], ["fs-s", "dense"], ["fs-l"]]
        assert r["n"] == 30 and r["has0"] is False and r["has34"] == 134 and r["gone"] is False


# ---------------------------------------------------------------- 1.15.0（清單 I32、172、147、I62、32）

def test_res_aliases_make_search_text():
    """I32：WQXGA、2.8K、4K、2560x1600 都寫進查找全文；只有型號推算的解析度也算；不認得的解析度只放 x 與 * 寫法。"""
    assert web.res_aliases(2560, 1600) == ["2560x1600", "2560*1600", "WQXGA", "QHD+", "2.5K"]
    assert "4K" in web.res_aliases(3840, 2160) and "WUXGA" in web.res_aliases(1920, 1200)
    assert web.res_aliases(1234, 567) == ["1234x567", "1234*567"]
    assert web.res_aliases(None, 1600) == [] and web.res_aliases("x", 1) == [] and web.res_aliases(0, 0) == []
    r = _rec("a", "Acme", "Foo")
    r.spec.res_w, r.spec.res_h = 2880, 1800
    x = web.model_row(r)["x"].lower()
    assert "2.8k" in x and "2880x1800" in x
    r2 = _rec("b", "Acme", "Bar")
    r2.res_inferred = "1920×1200"
    assert "wuxga" in web.model_row(r2)["x"].lower()
    assert "1920x1200" in web.model_row(r2)["x"]
    r3 = _rec("c", "Acme", "Baz")
    assert web.model_row(r3)["x"].endswith("OLED")  # 沒解析度就不多加東西


def _sim(key, brand, model, size, rw=None, hz=None, sdr=None, tech="OLED", conf="C"):
    r = _rec(key, brand, model, conf=conf, size=size, tech=tech)
    if rw:
        r.spec.res_w, r.spec.res_h = rw, rw * 10 // 16
    r.spec.refresh_hz, r.spec.sdr_nits = hz, sdr
    return r


def test_similar_models_by_spec_distance():
    """172：依規格距離排；不含 D／E、同品牌同機型；同機型只列最像的；太不像的不列；這款沒尺寸就不推薦。"""
    recs = [_sim("me", "Acme", "Foo", 14, 2880, 120, 400), _sim("me2", "Acme", "Foo", 16, 2880, 120, 400),
            _sim("near", "Bolt", "Bar", 14, 2880, 120, 400), _sim("near16", "Bolt", "Bar", 16, 2880, 120, 400),
            _sim("mid", "Cee", "Cat", 14.5, 2560, 90, 500), _sim("lcd", "Dee", "Dog", 14, 2880, 120, 400, tech="IPS"),
            _sim("far", "Eee", "Eel", 17.3, 1920, 60, 300, tech="IPS"), _sim("rum", "Fee", "Fox", 14, 2880, 120, 400, conf="D"),
            _sim("e", "Gee", "Gnu", 14, 2880, 120, 400, conf="E"), _sim("nosize", "Hee", "Hen", None)]
    s = _snap(recs)
    got = web.similar_models(s, "me")
    assert [r["k"] for r in got] == ["near", "lcd", "mid"]  # lcd 只差技術 1.5 級；mid 四項各差半級＝2 級
    assert got[0]["dist"] == 0 and got[0]["why"].startswith("相近：") and "OLED" in got[0]["why"]
    assert got[0]["dist"] <= got[1]["dist"] <= got[2]["dist"] <= web.SIMILAR_MAX_DIST
    assert web.similar_models(s, "nosize") == [] and web.similar_models(s, "missing") == []
    assert len(web.similar_models(s, "me", limit=1)) == 1


def test_lifecycle_stages():
    """147：傳聞階段、新上市、追蹤中、可能已停更；時間沒有時區也能算。"""
    now = datetime(2026, 12, 27, tzinfo=timezone.utc)
    r = _rec("a", "Acme", "Foo")
    r.first_seen, r.last_updated = now - timedelta(days=10), now
    l = web.lifecycle(r, now)
    assert l["stage"] == "新上市" and l["text"] == "新上市・已追蹤 10 天・今天有更新"
    r.first_seen, r.last_updated = now - timedelta(days=200), now - timedelta(days=30)
    assert web.lifecycle(r, now)["stage"] == "追蹤中" and "30 天沒有新消息" in web.lifecycle(r, now)["text"]
    r.last_updated = (now - timedelta(days=181)).replace(tzinfo=None)
    assert web.lifecycle(r, now)["stage"] == "可能已停更" and web.lifecycle(r, now)["quiet"] == 181
    d = _rec("d", "Acme", "Rumor", conf="D")
    d.first_seen = d.last_updated = now - timedelta(days=400)
    assert web.lifecycle(d, now)["stage"] == "傳聞階段"


def test_model_terms_only_what_page_shows():
    """I62：只列這款看得到的名詞；chips 不會算成 IPS；AMOLED 算 OLED；可信度一定有。"""
    r = _rec("a", "Acme", "Foo", tech="AMOLED")
    r.spec.refresh_hz, r.spec.cpu_platform = 120, "Apple M4 chips"
    names = [t for t, _ in web.model_terms(r)]
    assert names == ["OLED", "刷新率（Hz）", "可信度 A～E"]
    r2 = _rec("b", "Bolt", "Bar", tech="IPS")
    r2.spec.pwm_hz, r2.spec.dci_p3_pct, r2.spec.panel_model = 2400, 100, "NE140QDM-NX1"
    names2 = [t for t, _ in web.model_terms(r2)]
    assert "LCD 與 IPS" in names2 and "PWM 調光" in names2 and "色域（sRGB、DCI-P3、Adobe RGB）" in names2 and "面板料號" in names2
    assert "OLED" not in names2
    defs = dict(web.GLOSSARY)
    assert all(d == defs[t] for t, d in web.model_terms(r2))


def test_v115_model_page_and_print(site):
    """172、147、I62 在機型頁；32 列印按鈕在每頁、列印樣式藏掉導覽與按鈕；不用 inline style。"""
    app, base, _ = site
    c = login(base, "correct%20horse")
    keys = list(app.snap.records)
    for k in keys:
        app.snap.records[k].spec.size_inch = 14
    code, _, page = req(base + "/model?k=" + urllib.request.quote(keys[0], safe=""), headers={"Cookie": c})
    assert code == 200 and 'id="life"' in page and "已追蹤" in page
    assert 'id="terms"' in page and '<details class="term">' in page and "可信度 A～E" in page
    if len(keys) > 1:
        assert 'id="similar"' in page and ("相近" in page or "整體最接近" in page)
    assert "style=" not in page.split("<main")[-1]
    _, _, home = req(base + "/", headers={"Cookie": c})
    assert 'class="small printbtn"' in home.split("<footer")[1]
    _, _, css = req(base + "/static/app.css")
    pr = css.split("@media print{")[1]
    assert "header.top" in pr and "nav.tabbar" in pr and "button" in pr and ".scroll{overflow:visible" in pr
    _, _, js = req(base + "/static/app.js")
    blk = js.split("// ---------- 列印／存成 PDF")[1].split("// 市場訊號")[0]
    assert "window.print()" in blk and "beforeprint" in blk and "post(" not in blk and "fetch(" not in blk
    node = __import__("shutil").which("node")
    if node:
        assert subprocess.run([node, "--check", str(web.STATIC / "app.js")], capture_output=True, timeout=30).returncode == 0


def test_chart_notes_and_tables():
    """I40 每張圖附一句結論、I35 圖表可切成表格（1.16.0）。"""
    rows = [{"k": f"k{i}", "b": "B", "m": f"M{i}", "t": "OLED" if i % 2 else "IPS LCD", "sdr": 300 + i * 50, "p3": 60 + i * 4,
             "mk": "Samsung Display" if i < 5 else "BOE"} for i in range(8)]
    sc = web.chart_scatter(rows)
    # OLED 是 i=1,3,5,7：SDR 350,450,550,650 → 中位數 500；P3 64,72,80,88 → 76
    assert "OLED 4 款：SDR 中位數 500 nits、DCI-P3 中位數 76%" in sc["note"] and "LCD 4 款" in sc["note"]
    assert len(sc["table"]) == 8 and sc["table"][0]["sdr"] == 650 and sc["table"][0]["tech"] == "OLED"
    mk = web.chart_makers(rows)
    assert mk["note"].startswith("Samsung Display 最多（5 款，占 62%") and "前 3 家" not in mk["note"]
    assert [r["mk"] for r in mk["table"]] == ["Samsung Display", "BOE"] and mk["table"][0]["o"] + mk["table"][0]["l"] == 5
    assert web.scatter_note([]) == ""


def test_chart_issue_counts():
    """174 每期新機數圖：舊到新畫、表格新到舊，結論比較最近一期與平均。"""
    issues = [{"date": f"2026-12-{d:02d}", "counts": {"new": n, "updated": 1}} for d, n in ((20, 9), (13, 3), (6, 3))]
    ic = web.chart_issue_counts(issues)
    assert [b["date"] for b in ic["bars"]] == ["2026-12-06", "2026-12-13", "2026-12-20"]
    assert [r["date"] for r in ic["rows"]] == ["2026-12-20", "2026-12-13", "2026-12-06"]
    assert "最近一期（2026-12-20）新機 9 款，高於這 3 期平均 5.0 款" in ic["note"]
    assert all(0 <= float(b["y"]) <= web.CH_H and float(b["h"]) >= 0 for b in ic["bars"])
    assert float(ic["bars"][-1]["h"]) > float(ic["bars"][0]["h"])
    assert web.chart_issue_counts(issues[:1])["bars"] == []  # 只有一期不畫
    many = [{"date": f"2026-{m:02d}-{d:02d}", "counts": {"new": 1}} for m in range(1, 13) for d in (1, 15)][::-1] * 2
    assert len(web.chart_issue_counts(many)["bars"]) == web.ISSUE_CHART_MAX
    assert "接近" in web.chart_issue_counts([{"date": "2026-12-20", "counts": {"new": 4}},
                                              {"date": "2026-12-13", "counts": {"new": 4}}])["note"]


def test_issues_and_analysis_pages_show_notes_and_tables(site):
    app, base, _ = site
    c = login(base, "correct%20horse")
    app.snap.issues = [{"date": "2026-12-20", "counts": {"new": 5, "updated": 2}},
                       {"date": "2026-12-13", "counts": {"new": 2, "updated": 0}}]
    code, _, body = req(base + "/issues", headers={"Cookie": c})
    assert code == 200 and 'id="ch-issues"' in body and "每期新機數" in body and "看成表格" in body
    assert 'class="chartnote"' in body and 'style="' not in body
    rows = [{"k": f"k{i}", "b": "B", "m": f"M{i}", "t": "OLED", "sdr": 300 + i * 50, "p3": 60 + i * 4, "mk": "BOE"} for i in range(6)]
    page = app.render("analysis.html", an=app.snap.analysis, sc=web.chart_scatter(rows), mkc=web.chart_makers(rows),
                      cu=web.analysis_custom(app.snap, {}),  # DI-071：正式路由一定會傳 cu
                      ch_w=web.CH_W, ch_h=web.CH_H, ch_pad=web.CH_PAD).decode()
    # DI-071：散點、面板廠兩張圖各有一個表格；自選期間與 OLED 滲透率的表格另外算，不寫死總數
    assert page.count('class="charttable"') >= 2 and page.count('class="chartnote"') == 2 and "BOE 最多（6 款" in page
