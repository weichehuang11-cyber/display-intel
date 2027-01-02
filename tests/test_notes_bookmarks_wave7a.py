"""Wave 7A（36、I63、37、I66、142）：機型／料號／技術筆記與標籤、文章與訊號收藏、「已寫進報告」、只給自己的備註。
只用虛構的合成資料，不讀 data/panel-radar.sqlite，不連外。"""
from __future__ import annotations

import http.client
import json
import threading
from datetime import timedelta
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote

import pytest

from panel_radar import web
from panel_radar.schema import Confidence, PanelRecord, PanelSpec

STATIC = Path(web.__file__).parent / "web_static"
PW = "test-only-password-7a01"


def rec(key, brand, model, pm, tech):
    at = web.now_utc() - timedelta(days=10)
    return PanelRecord(key=key, spec=PanelSpec(brand=brand, model=model, panel_model=pm, panel_tech=tech, sdr_nits=400, size_inch=14.0),
                       confidence=Confidence.A, source_url="https://example.com/fake-article", source_name="虛構來源",
                       first_seen=at, last_updated=at)


A = rec("ZetaBrand|Alpha One|14|OLED|", "ZetaBrand", "Alpha One", "PM-7A1", "OLED")
B = rec("Omicron|Beta Two|14|IPS LCD|", "Omicron", "Beta Two", "PM-7A2", "IPS LCD")


@pytest.fixture()
def site(tmp_path):
    app = web.App(web.Settings(state_dir=tmp_path / "state", password=PW, cookie_secure=False), {})
    app.snap = web.Snapshot(built=web.now_utc(), records={r.key: r for r in (A, B)}, rows=[web.model_row(r) for r in (A, B)],
                            base_updated={r.key: r.last_updated.isoformat() for r in (A, B)}, events={}, issues=[],
                            issue_by_date={}, issue_search=[], analysis={}, signals=[], commit="test", data_at="",
                            last_run={}, overlay={}, market=[])
    srv = ThreadingHTTPServer(("127.0.0.1", 0), web.make_handler(app))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    token, _ = app.auth.login(PW, "127.0.0.1")
    port = srv.server_address[1]

    def req(method, path, body=None, xdi=True):
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        h = {"Cookie": "di_s=" + token, "Sec-Fetch-Site": "same-origin"}
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            h["Content-Type"] = "application/json"
            if xdi:
                h["X-DI"] = "1"
        c.request(method, path, body=data, headers=h)
        r = c.getresponse()
        out = (r.status, r.read().decode("utf-8"))
        c.close()
        return out

    def note(**kw):
        st, txt = req("POST", "/api/notes", kw)
        return st, json.loads(txt)

    yield app, req, note
    srv.shutdown()
    srv.server_close()


# ---------------------------------------------------------------- 純函式
def test_clean_tags_and_targets():
    assert web.clean_tags("客戶A, OLED、#待查 oled") == ["客戶A", "OLED", "待查"]
    assert len(web.clean_tags(",".join(f"t{i}" for i in range(30)))) == web.NOTE_TAGS_MAX
    assert web.note_target("art", "javascript:alert(1)") is None          # 文章只收 http/https
    assert web.note_target("page", "//evil.example/x") is None            # 頁面只收站內路徑
    assert web.note_target("page", "/signals?c=fab")["link"] == "/signals?c=fab"
    assert web.note_target("pm", "PM-7A1")["link"] == "/panel?p=PM-7A1"
    assert web.note_target("nope", "x") is None and web.note_target("model", "") is None
    assert web.note_key("pm", " pm-7a1 ") == web.note_key("pm", "PM-7A1")  # 料號、技術不分大小寫
    with pytest.raises(ValueError):
        web.note_apply({}, "comment", {"text": "  "}, "2026-12-28T00:00:00+00:00")
    with pytest.raises(ValueError):
        web.note_apply({}, "flag", {"flag": "share", "on": True}, "x")


# ---------------------------------------------------------------- 36／I63 筆記與標籤貼在機型、料號、技術
def test_notes_on_model_pm_tech_show_on_model_page(site):
    app, req, note = site
    st, j = note(op="save", type="model", val=A.key, label="ZetaBrand Alpha One", note="虛構筆記：等客戶確認亮度", tags="客戶A, 待查")
    assert st == 200 and j["ok"] and j["entry"]["tags"] == ["客戶A", "待查"]
    assert note(op="save", type="pm", val="PM-7A1", label="PM-7A1", note="料號筆記", tags="#面板")[0] == 200
    assert note(op="save", type="tech", val="OLED", label="OLED", note="", tags="技術追蹤")[0] == 200
    st, html = req("GET", "/model?k=" + quote(A.key, safe=""))
    assert st == 200 and 'id="notes"' in html and "虛構筆記：等客戶確認亮度" in html and "料號筆記" in html
    assert html.count('class="note-box"') == 3 and "#客戶A" in html and "#技術追蹤" in html
    # 換另一款同技術的機型：技術筆記共用，機型筆記不會跑過去
    _, html_b = req("GET", "/model?k=" + quote(B.key, safe=""))
    assert "虛構筆記：等客戶確認亮度" not in html_b
    # 存在 NAS 的 notes.json，不碰其他狀態檔格式
    raw = json.loads((app.state.root / "notes.json").read_text(encoding="utf-8"))
    assert {e["type"] for e in raw.values()} == {"model", "pm", "tech"}


# ---------------------------------------------------------------- 37 收藏文章與訊號、I66 已寫進報告（對答案）
def test_bookmarks_report_status_and_rate(site):
    app, req, note = site
    st, html = req("GET", "/model?k=" + quote(A.key, safe=""))
    assert 'class="small bm-art"' in html and 'data-val="https://example.com/fake-article"' in html
    assert note(op="flag", type="art", val="https://example.com/fake-article", label="虛構文章", flag="bm", on=True)[1]["ok"]
    assert note(op="flag", type="sig", val="/signals?c=fab", label="虛構訊號頁", flag="bm", on=True)[1]["ok"]
    _, html = req("GET", "/model?k=" + quote(A.key, safe=""))
    assert "★ 已收藏文章" in html
    st, j = note(op="flag", type="art", val="https://example.com/fake-article", label="虛構文章", flag="report", on=True)
    assert j["entry"]["report"] and j["entry"]["report_at"] and j["stats"] == {"n": 2, "bm": 2, "report": 1, "bm_report": 1, "rate": 50}
    _, txt = req("GET", "/api/notes?flag=todo")
    todo = json.loads(txt)["items"]
    assert [e["type"] for e in todo] == ["sig"]
    _, txt = req("GET", "/api/notes?flag=report")
    assert [e["label"] for e in json.loads(txt)["items"]] == ["虛構文章"]
    # 不安全的連結不收
    st, j = note(op="flag", type="art", val="javascript:alert(1)", label="x", flag="bm", on=True)
    assert st == 400 and not j["ok"]


# ---------------------------------------------------------------- 142 只給自己的備註、篩選、清空就刪除
def test_private_comments_filters_and_cleanup(site):
    app, req, note = site
    for t in ("第一則虛構備註", "第二則虛構備註"):
        st, j = note(op="comment", type="pm", val="PM-7A2", label="PM-7A2", text=t)
        assert st == 200
    assert [c["text"] for c in j["entry"]["cmts"]] == ["第一則虛構備註", "第二則虛構備註"]
    st, j = note(op="cdel", type="pm", val="PM-7A2", label="PM-7A2", i=0)
    assert [c["text"] for c in j["entry"]["cmts"]] == ["第二則虛構備註"]
    assert note(op="cdel", type="pm", val="PM-7A2", label="PM-7A2", i=9)[0] == 400
    note(op="save", type="model", val=B.key, label="Omicron Beta Two", note="", tags="競品")
    _, txt = req("GET", "/api/notes?tag=" + quote("競品"))
    v = json.loads(txt)
    assert [e["val"] for e in v["items"]] == [B.key] and ["競品", 1] in v["tags"]
    _, txt = req("GET", "/api/notes?type=pm")
    assert [e["val"] for e in json.loads(txt)["items"]] == ["PM-7A2"]
    # 全部清空 → 這筆刪掉
    note(op="cdel", type="pm", val="PM-7A2", label="PM-7A2", i=0)
    assert web.note_key("pm", "PM-7A2") not in app.state.notes()
    # 沒有 X-DI（不是從網頁發的）一律擋
    assert req("POST", "/api/notes", {"op": "save", "type": "model", "val": A.key, "note": "x"}, xdi=False)[0] == 403


# ---------------------------------------------------------------- 手機與桌機分開排
def test_drawer_and_layout_split():
    js = (STATIC / "app.js").read_text(encoding="utf-8")
    css = (STATIC / "app.css").read_text(encoding="utf-8")
    assert "notes-fab" in js and "notes-drawer" in js and "/api/notes" in js and "收藏這一頁" in js
    i = css.index("Wave 7A 筆記")
    part = css[i:]
    assert "@media (max-width:1023px){.notes-drawer{left:0;right:0;bottom:0" in part       # 手機：下方抽屜
    assert "@media (min-width:1024px){.notes-grid{grid-template-columns:repeat(3" in part   # 桌機：三欄、右側面板
    assert "width:420px" in part
