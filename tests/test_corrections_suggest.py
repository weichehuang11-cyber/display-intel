"""更正頁建議清單（web 1.22.0）：datalist 依欄位列出、建議值轉義、仍可自由輸入。
只用虛構資料，不讀 data/panel-radar.sqlite、不需網路。"""

import threading
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer

import pytest

from panel_radar import verify, web
from panel_radar.db import DB
from panel_radar.schema import Extraction, PanelSpec, RawArticle


XSS_MAKER = '"><img src=x onerror=alert(1)>'
XSS_MODEL = "Zed <script>alert(1)</script>"


def _art(title, body, url):
    return RawArticle(url=url, title=title, source="S", source_type="official", content=body,
                      published=datetime.now(timezone.utc))


def _make_db(path):
    db = DB(path)
    rows = [
        ("Acme", "Zed 14", 14, "OLED", "BOE", 120, "https://news.example.com/zed14"),
        ("Acme", "Zed 16", 16, "OLED", "BOE", 120, "https://news.example.com/zed16"),
        ("Bolt", "Qux 15", 15, "IPS LCD", "AUO", 60, "https://other.example.net/qux"),
        ("Hack", XSS_MODEL, 13, "OLED", XSS_MAKER, 90, "https://evil.example.com/x"),
    ]
    for brand, model, size, tech, maker, hz, url in rows:
        body = f"{brand} {model} has a {size}-inch {tech} panel from {maker} with {hz}Hz."
        a = _art(f"{brand} {model} laptop", body, url)
        ex = Extraction(relevant=True, panels=[PanelSpec(
            brand=brand, model=model, size_inch=size, panel_tech=tech, panel_maker=maker, refresh_hz=hz,
            evidence={"refresh_hz": f"{hz}Hz", "panel_maker": maker, "panel_tech": tech})])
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
    yield app, base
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


def _get(base, path, cookie):
    return _req(base + path, headers={"Cookie": cookie})


def _key(app, brand, model):
    return next(k for k, r in app.snap.records.items() if r.spec.brand == brand and r.spec.model == model)


def test_value_options_per_field_most_common_and_enums(site):
    app, _ = site
    opts = web.correction_value_options(app.snap)
    makers = [v for v in opts["panel_maker"] if v != "清空"]
    assert makers[0] == "BOE" and "AUO" in makers  # 出現兩次的排前面
    assert opts["touch"][:2] == ["是", "否"] and "清空" in opts["touch"]
    assert "OLED" in opts["panel_tech"] and "IPS LCD" in opts["panel_tech"]
    assert "120" in opts["refresh_hz"] and "60" in opts["refresh_hz"]
    assert "14" in opts["size_inch"]
    assert web.FIELD_PLACEHOLDERS["sdr_nits"].endswith("（nits）")
    notes = web.correction_note_options([], app.snap.records.values())
    assert notes[:5] == web.COMMON_CORRECTION_NOTES


def test_corrections_page_renders_datalists_per_field(site):
    app, base = site
    c = _login(base)
    code, _, page = _get(base, "/corrections", c)
    assert code == 200
    assert 'list="dl-models"' in page and 'id="dl-models"' in page
    k = _key(app, "Acme", "Zed 14")
    assert f'value="{k}"' in page.split('id="dl-models"')[1].split("</datalist>")[0]
    assert "Acme Zed 14" in page.split('id="dl-models"')[1].split("</datalist>")[0]
    assert 'id="dl-val-panel_maker"' in page and 'id="dl-val-sdr_nits"' in page and 'id="dl-val-touch"' in page
    maker_list = page.split('id="dl-val-panel_maker"')[1].split("</datalist>")[0]
    assert 'value="BOE"' in maker_list and 'value="AUO"' in maker_list
    touch_list = page.split('id="dl-val-touch"')[1].split("</datalist>")[0]
    assert 'value="是"' in touch_list and 'value="否"' in touch_list
    assert 'name="pv"' in page and "<select name=\"pv\"" not in page  # 新值仍是可自由輸入的 input
    assert 'name="pk"' in page and 'list="dl-models"' in page
    assert 'name="bn"' in page and 'list="dl-notes"' in page
    notes = page.split('id="dl-notes"')[1].split("</datalist>")[0]
    for n in web.COMMON_CORRECTION_NOTES:
        assert n in notes
    assert 'placeholder="例如 400（nits）"' in page or "data-ph=" in page
    from pathlib import Path
    js = (Path(web.__file__).parent / "web_static/app.js").read_text(encoding="utf-8")
    assert "dl-val-" in js and "pv-curmap" in js


def test_suggestion_values_are_escaped(site):
    app, base = site
    c = _login(base)
    _, _, page = _get(base, "/corrections", c)
    models = page.split('id="dl-models"')[1].split("</datalist>")[0]
    makers = page.split('id="dl-val-panel_maker"')[1].split("</datalist>")[0]
    assert XSS_MODEL not in page and XSS_MAKER not in page
    assert "&lt;script&gt;" in models
    assert "&lt;img" in makers or "&quot;&gt;&lt;img" in makers
    assert "<script>alert(1)</script>" not in page
    assert 'onerror=alert(1)' not in makers or "&lt;img src=x onerror=alert(1)&gt;" in makers


def test_free_text_preview_and_batch_still_work(site):
    app, base = site
    c = _login(base)
    k = _key(app, "Acme", "Zed 14")
    # 手打機型名稱、手打不在建議裡的新值
    q = urllib.parse.urlencode({"pk": "Zed 14", "pf": "sdr_nits", "pv": "777"})
    _, _, page = _get(base, "/corrections?" + q, c)
    assert 'id="impact"' in page or "預覽：" in page
    assert "目前值：" in page and "→ 新值：" in page
    preview = page.split('id="preview"')[1].split("</section>")[0]
    assert "777" in preview
    # 用 key 預覽也要看得到舊值 → 新值
    q2 = urllib.parse.urlencode({"pk": k, "pf": "refresh_hz", "pv": "144"})
    _, _, page = _get(base, "/corrections?" + q2, c)
    block = page.split('id="preview"')[1]
    assert "120" in block and "144" in block and "→" in block
    # 批次：品牌改成可打字的 input，手打品牌仍能篩出候選；新手打新值可預覽
    _, _, page = _get(base, "/corrections?bb=Acme&bf=sdr_nits&bstep=filter", c)
    assert 'name="bb"' in page and "<select name=\"bb\"" not in page
    cands = page.split('id="batch-cands"')[1].split("</table>")[0]
    assert "Zed 14" in cands and "Qux 15" not in cands
    k2 = _key(app, "Acme", "Zed 16")
    q3 = urllib.parse.urlencode([("bb", "Acme"), ("bf", "sdr_nits"), ("bv", "777"), ("bn", "手打來源說明"),
                                 ("bstep", "preview"), ("bk", k), ("bk", k2)])
    _, _, page = _get(base, "/corrections?" + q3, c)
    pv = page.split('id="batch-preview"')[1]
    assert "777" in pv and "舊值" in pv and "新值" in pv
    assert app.state.pending() == []
