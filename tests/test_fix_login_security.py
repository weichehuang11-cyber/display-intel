"""DI-063、DI-064、DI-072、DI-073、DI-074（12-28 攻擊檢視、裁判確認）：登入與對外安全。
只用虛構密碼與本機隨機埠，不連外。"""
import http.client
import json
import socket
import threading
from datetime import timedelta
from http.server import ThreadingHTTPServer

import pytest

from display_intel import web

PW = "a-fake-password-for-tests"
FUNNEL = {"Tailscale-Funnel-Request": "?1"}


def test_password_change_invalidates_old_sessions(tmp_path):
    st = web.State(tmp_path)
    a = web.Auth(PW, st, secure=True)
    tok, _ = a.login(PW, "100.64.0.5")
    assert a.check("di_s=" + tok)
    b = web.Auth("another-fake-password-xyz", st, secure=True)
    assert not b.check("di_s=" + tok)


def test_old_format_sessions_are_not_trusted(tmp_path):
    st = web.State(tmp_path)
    a = web.Auth(PW, st, secure=True)
    import hashlib
    old = "oldtoken"
    web._write_json(a.path, {hashlib.sha256(old.encode()).hexdigest(): (web.now_utc() + timedelta(days=9)).isoformat()})
    assert not a.check("di_s=" + old)


def test_external_request_limits_tailnet_session_to_7_days(tmp_path, monkeypatch):
    st = web.State(tmp_path)
    a = web.Auth(PW, st, secure=True)
    tok, _ = a.login(PW, "100.64.0.5", external=False)
    assert a.check("di_s=" + tok, external=True)  # 剛登入，外網也能用
    s = web._read_json(a.path, {})
    for v in s.values():
        v["at"] = (web.now_utc() - timedelta(days=8)).isoformat()
    web._write_json(a.path, s)
    assert a.check("di_s=" + tok, external=False)  # 家裡照舊 30 天
    assert not a.check("di_s=" + tok, external=True)  # 外網只認 7 天內的
    tok2, _ = a.login(PW, "198.51.100.7", external=True)
    assert a.check("di_s=" + tok2, external=True)


def test_logout_all(tmp_path):
    st = web.State(tmp_path)
    a = web.Auth(PW, st, secure=True)
    t1, _ = a.login(PW, "100.64.0.5")
    t2, _ = a.login(PW, "100.64.0.6")
    a.logout_all()
    assert not a.check("di_s=" + t1) and not a.check("di_s=" + t2)


def test_known_device_not_blocked_by_global_external_pause(tmp_path):
    st = web.State(tmp_path)
    a = web.Auth(PW, st, secure=True)
    dev = a.device_token()
    for i in range(web.EXT_LOCK_FAILS):
        a.login("wrong", f"203.0.113.{i}", external=True)
    a.login("wrong", "198.51.100.9", external=True)  # 暫停中：這 10 秒的名額被亂試的用掉
    tok, err = a.login(PW, "198.51.100.7", external=True)
    assert tok is None and "限速" in err  # 沒有記號的要等一下（DI-063：限速，不是整個擋住）
    assert a.device_ok("di_d=" + dev)
    tok, err = a.login(PW, "198.51.100.7", external=True, known_device=a.device_ok("di_d=" + dev))
    assert tok and not err
    assert not a.device_ok("di_d=" + dev[:-1] + ("0" if dev[-1] != "0" else "1"))  # 改一碼就不認
    assert not web.Auth("another-fake-password-xyz", st, secure=True).device_ok("di_d=" + dev)  # 改密碼就失效


@pytest.fixture()
def site(tmp_path):
    app = web.App(web.Settings(state_dir=tmp_path / "state", password=PW, cookie_secure=False), {})
    app.snap = web.Snapshot(built=web.now_utc(), records={}, rows=[], base_updated={}, events={}, issues=[], issue_by_date={},
                            issue_search=[], analysis={}, signals=[], commit="test", data_at="2026-12-01", last_run={},
                            overlay={}, market=[])
    srv = ThreadingHTTPServer(("127.0.0.1", 0), web.make_handler(app))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield app, srv.server_address[1]
    srv.shutdown()


def _req(port, method, path, body=None, headers=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    c.request(method, path, body=body, headers=headers or {})
    r = c.getresponse()
    return r.status, r.getheaders(), r.read().decode("utf-8", "replace")


def test_version_json_hides_details_when_not_logged_in(site):
    app, port = site
    code, _, body = _req(port, "GET", "/version.json")
    j = json.loads(body)
    assert code == 200 and set(j) == {"version", "commit"}
    tok, _ = app.auth.login(PW, "127.0.0.1")
    j = json.loads(_req(port, "GET", "/version.json", headers={"Cookie": "di_s=" + tok})[2])
    assert {"data_at", "synced_at", "sync_error"} <= set(j)


def test_login_sets_device_cookie(site):
    app, port = site
    code, hdrs, _ = _req(port, "POST", "/login", body=f"password={PW}", headers={"Content-Type": "application/x-www-form-urlencoded"})
    cookies = [v for k, v in hdrs if k.lower() == "set-cookie"]
    assert code == 303 and any(c.startswith("di_s=") for c in cookies) and any(c.startswith("di_d=") for c in cookies)
    assert all("HttpOnly" in c and "SameSite=Strict" in c for c in cookies)


def test_cross_site_without_origin_is_rejected(site):
    app, port = site
    tok, _ = app.auth.login(PW, "127.0.0.1")
    code, _, _ = _req(port, "POST", "/watch/mute", body="v=x", headers={"Cookie": "di_s=" + tok, "Sec-Fetch-Site": "cross-site",
                                                                       "Content-Type": "application/x-www-form-urlencoded"})
    assert code == 403


def test_negative_content_length_is_400(site):
    app, port = site
    s = socket.create_connection(("127.0.0.1", port), timeout=5)
    s.sendall(b"POST /login HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Length: -1\r\n\r\n")
    data = s.recv(200)
    s.close()
    assert data.startswith(b"HTTP/1.0 400") or data.startswith(b"HTTP/1.1 400")


def test_logout_all_route(site):
    app, port = site
    tok, _ = app.auth.login(PW, "127.0.0.1")
    other, _ = app.auth.login(PW, "127.0.0.2")
    code, hdrs, _ = _req(port, "POST", "/logout-all", body="", headers={"Cookie": "di_s=" + tok, "Sec-Fetch-Site": "same-origin"})
    assert code == 303 and not app.auth.check("di_s=" + other)


def test_status_page_has_logout_all(site):
    app, port = site
    tok, _ = app.auth.login(PW, "127.0.0.1")
    assert 'action="/logout-all"' in _req(port, "GET", "/settings", headers={"Cookie": "di_s=" + tok})[2]  # DI-116 起在設定頁


# ---------------------------------------------------------------- 12-29 交互攻擊後補修（DI-063、072、073、098、101）


def test_di063_pause_is_slow_lane_not_block(tmp_path, monkeypatch):
    """外網全體暫停時，沒登入過的瀏覽器不是整個被擋：全部外網合計每 10 秒收一次密碼，對的照樣進得去。"""
    a = web.Auth(PW, web.State(tmp_path), secure=True)
    clock = [1000.0]
    monkeypatch.setattr(web.time, "time", lambda: clock[0])
    for i in range(web.EXT_LOCK_FAILS):
        a.login("wrong", f"203.0.113.{i}", external=True)
    tok, err = a.login(PW, "198.51.100.7", external=True)
    assert tok and not err  # 名額空著：新裝置對的密碼可以登入
    a.login("wrong", "198.51.100.8", external=True)
    tok, err = a.login(PW, "198.51.100.7", external=True)
    assert tok is None and "限速" in err
    clock[0] += web.EXT_SLOW_SECONDS + 1
    tok, err = a.login(PW, "198.51.100.7", external=True)
    assert tok and not err


FUNNEL = {"X-Forwarded-For": "198.51.100.7", "Tailscale-Funnel-Request": "?1"}


def test_di072_external_unauth_version_only_ok(site):
    app, port = site
    code, _, body = _req(port, "GET", "/version.json", headers=FUNNEL)
    assert code == 200 and json.loads(body) == {"ok": True}
    page = _req(port, "GET", "/login", headers=FUNNEL)[2]
    assert web.WEB_VERSION not in page
    assert web.WEB_VERSION in _req(port, "GET", "/login")[2]  # 家裡照舊看得到版本


@pytest.mark.parametrize("path", ["/logout-all", "/watch/mute", "/signals/review", "/login"])
def test_di073_proxied_post_without_origin_and_sec_fetch_site_rejected(site, path):
    app, port = site
    tok, _ = app.auth.login(PW, "127.0.0.1")
    code, _, _ = _req(port, "POST", path, body="v=x", headers={"Cookie": "di_s=" + tok, "X-Forwarded-For": "100.64.0.9",
                                                               "Content-Type": "application/x-www-form-urlencoded"})
    assert code == 403
    assert app.auth.check("di_s=" + tok)  # /logout-all 沒有生效


def test_di098_same_site_other_port_rejected_even_with_matching_host(site):
    """同一台 NAS 別的埠的服務（same-site）送表單：代理把埠拿掉時 Origin 和 Host 比得過，以前會放行。"""
    app, port = site
    tok, _ = app.auth.login(PW, "127.0.0.1")
    h = {"Cookie": "di_s=" + tok, "Origin": "https://nas.example.ts.net:8443", "X-Forwarded-Host": "nas.example.ts.net",
         "Sec-Fetch-Site": "same-site", "X-Forwarded-For": "100.64.0.9", "Content-Type": "application/x-www-form-urlencoded"}
    assert _req(port, "POST", "/logout-all", body="", headers=h)[0] == 403
    assert app.auth.check("di_s=" + tok)


def test_di098_get_logout_does_not_log_out(site):
    app, port = site
    tok, _ = app.auth.login(PW, "127.0.0.1")
    code, _, body = _req(port, "GET", "/logout", headers={"Cookie": "di_s=" + tok})
    assert code == 200 and 'method="post"' in body and app.auth.check("di_s=" + tok)
    code, hdrs, _ = _req(port, "POST", "/logout", body="", headers={"Cookie": "di_s=" + tok, "Sec-Fetch-Site": "same-origin"})
    assert code == 303 and not app.auth.check("di_s=" + tok)


def test_di101_login_page_ignores_free_text(site):
    app, port = site
    from urllib.parse import quote
    page = _req(port, "GET", "/login?e=" + quote("系統公告：請改到別的網址登入"))[2]
    assert "系統公告" not in page
    assert "已全部登出" in _req(port, "GET", "/login?e=all-out")[2]
    code, hdrs, page = _req(port, "POST", "/login", body="password=nope", headers={"Sec-Fetch-Site": "same-origin",
                                                                                   "Content-Type": "application/x-www-form-urlencoded"})
    assert code == 401 and "密碼不對" in page and not any(k.lower() == "location" for k, _ in hdrs)
