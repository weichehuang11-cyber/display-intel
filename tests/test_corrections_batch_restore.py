"""Wave 5B：更正來源連結（I47）、批次更正（I48）、更正還原（I49）、可信度原因（I52）、這筆抓錯（I96）。
只用虛構／合成資料（tmp_path 裡新建的 sqlite），不讀 data/panel-radar.sqlite、不需網路。"""

import json
import threading
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

from panel_radar import verify, web
from panel_radar.db import DB
from panel_radar.schema import Extraction, PanelSpec, RawArticle


def _art(title, body, url):
    return RawArticle(url=url, title=title, source="S", source_type="official", content=body,
                      published=datetime.now(timezone.utc))


def _make_db(path):
    db = DB(path)
    for brand, model, size, tech, url in [("Acme", "Zed 14", 14, "OLED", "https://news.example.com/zed14"),
                                          ("Acme", "Zed 16", 16, "OLED", "https://news.example.com/zed16"),
                                          ("Bolt", "Qux 15", 15, "IPS LCD", "https://other.example.net/qux")]:
        a = _art(f"{brand} {model} laptop", f"{brand} {model} has a {size}-inch {tech} panel with 120Hz.", url)
        ex = Extraction(relevant=True, panels=[PanelSpec(brand=brand, model=model, size_inch=size, panel_tech=tech,
                                                         refresh_hz=120, evidence={"refresh_hz": "120Hz"})])
        verify.ingest(db, [(a, ex, [])])
    db.mark_reported([e["id"] for e in db.unreported_events()])
    db.conn.execute("UPDATE events SET reported_at = ?", ((datetime.now(timezone.utc) - timedelta(days=1)).isoformat(),))
    db.conn.commit()
    db.close()


@pytest.fixture
def site(tmp_path):
    _make_db(tmp_path / "panel-radar.sqlite")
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


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


_opener = urllib.request.build_opener(_NoRedirect)


def _req(url, data=None, headers=None):
    r = urllib.request.Request(url, data=data, headers=headers or {})
    try:
        resp = _opener.open(r, timeout=20)
        return resp.status, dict(resp.headers), resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read().decode("utf-8", "replace")


def _login(base):
    code, h, _ = _req(base + "/login", data=b"password=correct%20horse")
    assert code == 303
    return h.get("Set-Cookie", "").split(";")[0]


def _api(base, path, cookie, obj):
    code, _, body = _req(base + path, data=json.dumps(obj).encode(),
                         headers={"Cookie": cookie, "Content-Type": "application/json", "X-DI": "1"})
    return code, json.loads(body)


def _form(base, path, cookie, pairs):
    return _req(base + path, data=urllib.parse.urlencode(pairs).encode(),
                headers={"Cookie": cookie, "Content-Type": "application/x-www-form-urlencoded"})


def _get(base, path, cookie):
    return _req(base + path, headers={"Cookie": cookie})


def _key(app, brand, model):
    return next(k for k, r in app.snap.records.items() if r.spec.brand == brand and r.spec.model == model)


# ---------------------------------------------------------------- I47


def test_i47_source_url_link_only_for_http_https(site):
    app, base, _ = site
    c = _login(base)
    assert web.correction_source_url("https://ex.example/a") == "https://ex.example/a"
    assert web.correction_source_url("http://ex.example/a") == "http://ex.example/a"
    for bad in ["javascript:alert(1)", "data:text/html,x", "ftp://ex.example/a", "ex.example/a", "https://a b", ""]:
        assert web.correction_source_url(bad) == ""
    k = _key(app, "Bolt", "Qux 15")
    code, j = _api(base, "/api/correct", c, {"key": k, "values": {"sdr_nits": "400", "source_url": "https://src.example.org/spec"},
                                             "note": "官方規格表"})
    assert code == 200 and j["ok"], j
    good = j["csv"]
    code, j = _api(base, "/api/correct", c, {"key": k, "values": {"sdr_nits": "450", "source_url": "javascript:alert(1)"},
                                             "note": "論壇"})
    assert code == 200 and "沒有存成連結" in j["message"]
    bad = j["csv"]
    meta = app.state.correction_meta()
    assert meta[good]["source_url"] == "https://src.example.org/spec" and bad not in meta
    # CSV 格式不變：來源網址不進 CSV
    p = next(p for p in app.state.pending() if p["csv"] == good)
    assert "src.example.org" not in p["csv_text"]
    _, _, page = _get(base, "/corrections", c)
    assert 'href="https://src.example.org/spec"' in page and "來源連結" in page
    assert "javascript:alert" not in page


# ---------------------------------------------------------------- I48


def test_i48_batch_preview_confirm_and_cancel(site):
    app, base, _ = site
    c = _login(base)
    k1, k2, k3 = _key(app, "Acme", "Zed 14"), _key(app, "Acme", "Zed 16"), _key(app, "Bolt", "Qux 15")
    # 候選清單：品牌篩選
    _, _, page = _get(base, "/corrections?bb=Acme&bf=sdr_nits&bstep=filter", c)
    cands = page.split('id="batch-cands"')[1].split("</table>")[0]
    assert "Zed 14" in cands and "Zed 16" in cands and "Qux 15" not in cands
    # 關鍵字篩選
    cands2 = web.batch_candidates(app.snap, "", "zed 16", "sdr_nits")
    assert [x["key"] for x in cands2] == [k2]
    # 預覽：列出所有勾選機型、舊值 → 新值，不寫入
    q = urllib.parse.urlencode([("bf", "sdr_nits"), ("bv", "500"), ("bn", "批次測試"), ("bstep", "preview"),
                                ("bk", k1), ("bk", k2), ("bk", k3)])
    _, _, page = _get(base, "/corrections?" + q, c)
    pv = page.split('id="batch-preview"')[1]
    assert pv.count('class="bprow"') == 3
    for name in ("Acme Zed 14", "Acme Zed 16", "Bolt Qux 15"):
        assert name in pv
    assert "（空白）" in pv and "500" in pv and "確認套用 3 台" in pv and 'id="batch-cancel"' in pv
    assert app.state.pending() == [] and all(app.snap.records[k].spec.sdr_nits is None for k in (k1, k2, k3))
    # 取消：不變
    code, h, _ = _form(base, "/corrections/batch", c, [("act", "cancel"), ("bf", "sdr_nits"), ("bv", "500"),
                                                       ("bn", "批次測試"), ("bk", k1)])
    assert code == 303 and "bt=cancel" in h["Location"]
    assert app.state.pending() == [] and app.snap.records[k1].spec.sdr_nits is None
    # 有一台驗證不過：整批不寫
    code, _, _ = _form(base, "/corrections/batch", c, [("act", "confirm"), ("bf", "sdr_nits"), ("bv", "=evil()"),
                                                       ("bn", "批次測試"), ("bk", k1), ("bk", k2)])
    assert code == 400 and app.state.pending() == []
    # 確認後才寫入：每台一筆 NAS 更正，不送 GitHub
    code, h, _ = _form(base, "/corrections/batch", c, [("act", "confirm"), ("bf", "sdr_nits"), ("bv", "500"),
                                                       ("bn", "批次測試"), ("bu", "https://batch.example.org/x"),
                                                       ("bk", k1), ("bk", k2), ("bk", k3)])
    assert code == 303 and "bt=ok" in h["Location"]
    rows = app.state.pending()
    assert len(rows) == 3 and {p["key"] for p in rows} == {k1, k2, k3}
    assert all(p["status"] == "nas" for p in rows) and len({p["csv"] for p in rows}) == 3
    assert all(app.snap.records[k].spec.sdr_nits == 500 for k in (k1, k2, k3))
    assert all((app.state.root / "corrections" / p["csv"]).exists() for p in rows)
    assert all(app.state.correction_meta()[p["csv"]]["source_url"] == "https://batch.example.org/x" for p in rows)


# ---------------------------------------------------------------- I49


def test_i49_restore_returns_old_value_and_keeps_record(site):
    app, base, _ = site
    c = _login(base)
    k = _key(app, "Bolt", "Qux 15")
    code, j = _api(base, "/api/correct", c, {"key": k, "values": {"sdr_nits": "400"}, "note": "測試"})
    assert code == 200 and app.snap.records[k].spec.sdr_nits == 400
    name = j["csv"]
    code, h, _ = _form(base, "/corrections/restore", c, [("csv", name)])
    assert code == 303 and "rs=ok" in h["Location"]
    assert app.snap.records[k].spec.sdr_nits is None  # 回到更正前
    p = next(p for p in app.state.pending() if p["csv"] == name)
    assert p["status"] == "restored" and p.get("restored")  # 紀錄保留
    assert (app.state.root / "corrections" / name).exists()
    _, _, page = _get(base, "/corrections?rs=ok", c)
    assert "已還原" in page and name in page
    # 再按一次不會改
    assert "rs=done" in _form(base, "/corrections/restore", c, [("csv", name)])[1]["Location"]
    # 已送到 GitHub 的不假裝能還原
    code, j = _api(base, "/api/correct", c, {"key": k, "values": {"sdr_nits": "420"}, "note": "測試2"})
    name2 = j["csv"]
    rows = app.state.pending()
    for r in rows:
        if r["csv"] == name2:
            r["status"] = "pushed"
    app.state.save_pending(rows)
    _, _, page = _get(base, "/corrections", c)
    assert "PR 沒合併，停止套用" in page
    # 已合併進 repo（repo 的 corrections/ 有同名 CSV）的不假裝能還原
    tmp = app.cfg["corrections_dir"]
    (Path(tmp) / name2).write_text((app.state.root / "corrections" / name2).read_text(encoding="utf-8"), encoding="utf-8")
    app.rebuild()
    code, h, _ = _form(base, "/corrections/restore", c, [("csv", name2)])
    assert "rs=pushed" in h["Location"]
    assert next(p for p in app.state.pending() if p["csv"] == name2)["status"] == "pushed"
    _, _, page = _get(base, "/corrections", c)
    assert "已合併進 repo，不能在這裡還原" in page


def test_di065_pushed_but_pr_closed_can_stop_applying(site):
    """DI-065：送到 GitHub、PR 被關掉沒合併的更正，NAS 上可以停止套用（紀錄保留、標「PR 沒合併」）。"""
    app, base, _ = site
    c = _login(base)
    k = _key(app, "Bolt", "Qux 15")
    code, j = _api(base, "/api/correct", c, {"key": k, "values": {"sdr_nits": "430"}, "note": "虛構"})
    name = j["csv"]
    rows = app.state.pending()
    for r in rows:
        if r["csv"] == name:
            r.update(status="pushed", pr=999)
    app.state.save_pending(rows)
    app.rebuild()
    assert app.snap.records[k].spec.sdr_nits == 430
    code, h, _ = _form(base, "/corrections/restore", c, [("csv", name)])
    assert code == 303 and "rs=ok" in h["Location"]
    assert app.snap.records[k].spec.sdr_nits is None
    p = next(p for p in app.state.pending() if p["csv"] == name)
    assert p["status"] == "restored" and p["pr_not_merged"] and p["pr"] == 999
    _, _, page = _get(base, "/corrections", c)
    assert "（PR 沒合併）" in page


# ---------------------------------------------------------------- I52


def test_i52_confidence_reasons_details(site, monkeypatch):
    app, base, _ = site
    c = _login(base)
    k = _key(app, "Acme", "Zed 14")
    _, _, page = _get(base, "/model?k=" + urllib.parse.quote(k, safe=""), c)
    det = page.split('<details class="conf" id="conf">')[1].split("</details>")[0]
    assert "<summary>" in det and "<li>" in det and "news.example.com" in det and "原因待補" not in det
    stub = SimpleNamespace(confidence=SimpleNamespace(value="", label="?"), field_sources={}, corroborated={}, source_url="")
    assert web.confidence_reasons(stub, [])["reasons"] == []
    monkeypatch.setattr(web, "confidence_reasons", lambda rec, flags=None: {"level": "", "label": "", "meaning": "", "reasons": []})
    _, _, page = _get(base, "/model?k=" + urllib.parse.quote(k, safe=""), c)
    det = page.split('<details class="conf" id="conf">')[1].split("</details>")[0]
    assert "原因待補" in det


# ---------------------------------------------------------------- I96


def test_i96_fix_link_opens_form_with_field_and_writes_nothing(site):
    app, base, _ = site
    c = _login(base)
    k = _key(app, "Acme", "Zed 14")
    kq = urllib.parse.quote(k, safe="")
    _, _, page = _get(base, "/model?k=" + kq, c)
    assert "fix=_all#fix" in page and "fix=refresh_hz#fix" in page and 'id="fixhint"' not in page
    before = (app.state.pending(), app.snap.records[k].spec.refresh_hz)
    _, _, page = _get(base, "/model?k=" + kq + "&fix=refresh_hz", c)
    assert 'id="fixhint"' in page and 'id="fix-refresh_hz"' in page and "★" in page
    inp = page.split('id="fix-refresh_hz"')[1].split("</label>")[0]
    assert 'name="refresh_hz"' in inp and "autofocus" in inp and "value=" not in inp  # 不預填會被送出的值
    _, _, page = _get(base, "/model?k=" + kq + "&fix=res_w", c)
    assert 'id="fix-res"' in page
    _, _, page = _get(base, "/model?k=" + kq + "&fix=_all", c)
    assert 'id="fixhint"' in page and "整筆資料抓錯" in page
    _, _, page = _get(base, "/model?k=" + kq + "&fix=%3Cscript%3E", c)
    assert 'id="fixhint"' not in page
    assert (app.state.pending(), app.snap.records[k].spec.refresh_hz) == before
