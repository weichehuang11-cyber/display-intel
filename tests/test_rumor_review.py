"""Batch 2B 週報對答案閉環（I55、I56、I53、I97、I50）。不需網路與金鑰；資料全是虛構的，暫存資料庫與暫存狀態目錄。"""

import json
import sqlite3
import threading
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer

import pytest

from panel_radar import corrections, signals, web
from panel_radar.db import DB
from panel_radar.schema import Confidence, PanelRecord, PanelSpec

NOW = datetime.now(timezone.utc)

# 虛構機型：(品牌, 機型, 尺寸, SDR, 面板型號)
MODELS = [
    ("Alpha", "Book 14", 14, 300, "XP140A"),
    ("Alpha", "Book 16", 16, 300, "XP160A"),   # 同品牌、同系列、同原值 → 要提示
    ("Alpha", "Zeta 13", 13.3, 500, "XP133Z"),  # 同品牌但原值差很多 → 不提示
    ("Bravo", "Kilo 14", 14, 305, "XP140A"),   # 不同品牌、同面板料號、原值相近（差 1.7%）→ 要提示
    ("Cyan", "Lima 15", 15.6, 300, "QQ156"),   # 不同品牌、不同料號 → 不提示
]

# 虛構產業訊號：(標題, 可信度, 來源, 幾天前)
EVENTS = [
    ("傳聞甲：某廠 Tandem OLED 筆電", "D", "謠言網", 45),
    ("傳聞乙：某廠 2.8K 120Hz 面板", "D", "謠言網", 40),
    ("傳聞丙：某廠 Mini LED 量產", "D", "小道週刊", 35),
    ("傳聞丁：新面板廠產線", "D", "小道週刊", 5),     # 未到期
    ("官方：某廠發表會", "A", "官方新聞稿", 50),       # 不是傳聞
]


def _rec(b, m, sz, sdr, pm):
    return PanelRecord(key=f"{b}|{m}", spec=PanelSpec(brand=b, model=m, size_inch=sz, panel_tech="IPS LCD", res_w=1920,
                                                       res_h=1200, sdr_nits=sdr, panel_model=pm, refresh_hz=60),
                       confidence=Confidence("B"), source_url="https://example.com", source_name="S",
                       first_seen=NOW - timedelta(days=60), last_updated=NOW - timedelta(days=60))


def _db(path):
    db = DB(path)
    for m in MODELS:
        db.put_panel(_rec(*m))
    for title, conf, src, ago in EVENTS:
        db.add_event("industry", "announcement", {"title": title, "note": f"{title} 的摘要"}, conf,
                     "https://example.com/" + str(ago), src)
        db.conn.execute("UPDATE events SET created_at=? WHERE id=(SELECT MAX(id) FROM events)",
                        ((NOW - timedelta(days=ago)).isoformat(),))
    db.conn.commit()
    db.close()


def _dump(path):
    c = sqlite3.connect(str(path))
    try:
        return [tuple(r) for r in c.execute("SELECT * FROM events ORDER BY id")], \
               [tuple(r) for r in c.execute("SELECT * FROM panels ORDER BY key")]
    finally:
        c.close()


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def _req(url, cookie="", data=None, headers=None):
    h = {"Sec-Fetch-Site": "same-origin"} | ({"Cookie": cookie} if cookie else {}) | (headers or {})
    op = urllib.request.build_opener(_NoRedirect)
    try:
        r = op.open(urllib.request.Request(url, data=data, headers=h), timeout=20)
        return r.status, dict(r.headers), r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read().decode("utf-8", "replace")


def _api(base, cookie, path, obj):
    code, _, body = _req(base + path, cookie, json.dumps(obj).encode(), {"X-DI": "1", "Content-Type": "application/json"})
    return code, json.loads(body)


def _mark(base, cookie, sid, mark):
    data = urllib.parse.urlencode({"id": sid, "mark": mark, "back": "/signals?days=0"}).encode()
    return _req(base + "/signals/review", cookie, data, {"Content-Type": "application/x-www-form-urlencoded"})


def _make(tmp_path, repo_corr=None):
    _db(tmp_path / "panel-radar.sqlite")
    (tmp_path / "corr").mkdir(exist_ok=True)
    cfg = {"report": {"database": str(tmp_path / "panel-radar.sqlite"), "output_dir": str(tmp_path / "out")},
           "corrections_dir": str(tmp_path / "corr"), "corrections": repo_corr or [], "price": {}}
    app = web.App(web.Settings(repo_dir=tmp_path, state_dir=tmp_path / "state", password="demo pass 123",
                               cookie_secure=False), cfg)
    app.rebuild()
    return app, cfg


@pytest.fixture
def site(tmp_path):
    corr = [{"brand": "Alpha", "model": "Book 14", "set": {"sdr_nits": 400}, "note": "虛構實測"}]
    app, cfg = _make(tmp_path, corr)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), web.make_handler(app))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    code, h, _ = _req(base + "/login", data=b"password=demo%20pass%20123")
    assert code == 303
    yield app, cfg, base, h.get("Set-Cookie", "").split(";")[0], tmp_path
    srv.shutdown()


def _rumor_ids(app):
    return {s["title"]: s["id"] for s in app.snap.market if s["conf"] == "D"}


# ---------------------------------------------------------------- I55 標記

def test_i55_mark_persists_and_original_untouched(site):
    app, cfg, base, c, tmp = site
    before_src = _dump(tmp / "panel-radar.sqlite")
    before_sig = {s["id"]: (s["title"], s["summary"], s["conf"], s["src"]) for s in app.snap.market}
    ids = _rumor_ids(app)
    code, h, _ = _mark(base, c, ids["傳聞甲：某廠 Tandem OLED 筆電"], "refuted")
    assert code == 303 and h["Location"].startswith("/signals?days=0") and "rv=ok" in h["Location"]
    _mark(base, c, ids["傳聞乙：某廠 2.8K 120Hz 面板"], "confirmed")
    # 重新整理（含重建快照、重開 App 讀同一個狀態目錄）標記仍在
    app.rebuild()
    app2 = web.App(app.settings, cfg)
    rv = app2.state.rumor_reviews()
    assert rv[str(ids["傳聞甲：某廠 Tandem OLED 筆電"])]["mark"] == "refuted"
    assert rv[str(ids["傳聞乙：某廠 2.8K 120Hz 面板"])]["mark"] == "confirmed"
    assert (tmp / "state" / "rumor_review.json").exists()
    _, _, page = _req(base + "/signals?days=0", c)
    assert "已推翻" in page and "取消標記" in page and "傳聞對答案" in page
    # 不改寫原文：來源資料庫一字不差，訊號標題、摘要、可信度、來源不變
    assert _dump(tmp / "panel-radar.sqlite") == before_src
    assert {s["id"]: (s["title"], s["summary"], s["conf"], s["src"]) for s in app.snap.market} == before_sig
    # 非傳聞不能標
    off = next(s["id"] for s in app.snap.market if s["conf"] == "A")
    code, h, _ = _mark(base, c, off, "refuted")
    assert "rv=bad" in h["Location"] and str(off) not in app.state.rumor_reviews()
    # 取消標記
    _mark(base, c, ids["傳聞乙：某廠 2.8K 120Hz 面板"], "clear")
    assert str(ids["傳聞乙：某廠 2.8K 120Hz 面板"]) not in app.state.rumor_reviews()
    # 沒登入不能標
    code, _, _ = _mark(base, "", ids["傳聞丙：某廠 Mini LED 量產"], "refuted")
    assert code == 401 and str(ids["傳聞丙：某廠 Mini LED 量產"]) not in app.state.rumor_reviews()


# ---------------------------------------------------------------- I56 到期提醒

def test_i56_overdue_lists_only_unmarked_expired(site):
    app, cfg, base, c, tmp = site
    ids = _rumor_ids(app)
    od = {s["title"] for s in signals.overdue(app.snap.market, app.state.rumor_reviews())}
    assert od == {"傳聞甲：某廠 Tandem OLED 筆電", "傳聞乙：某廠 2.8K 120Hz 面板", "傳聞丙：某廠 Mini LED 量產"}
    _mark(base, c, ids["傳聞甲：某廠 Tandem OLED 筆電"], "confirmed")
    _mark(base, c, ids["傳聞乙：某廠 2.8K 120Hz 面板"], "refuted")
    od = signals.overdue(app.snap.market, app.state.rumor_reviews())
    assert [s["title"] for s in od] == ["傳聞丙：某廠 Mini LED 量產"]
    assert od[0]["due"] == (datetime.strptime(od[0]["date"], "%Y-%m-%d") + timedelta(days=30)).strftime("%Y-%m-%d")
    _, _, page = _req(base + "/signals?days=0", c)
    due = page.split("到期仍未對答案")[1].split("來源錯誤率")[0]
    assert "傳聞丙" in due and "傳聞甲" not in due and "傳聞乙" not in due and "傳聞丁" not in due and "官方" not in due
    assert "加 30 天當到期日" in due


# ---------------------------------------------------------------- I53 來源錯誤率

def test_i53_source_error_rate_needs_marks(site):
    app, cfg, base, c, tmp = site
    r = signals.source_errors(app.snap.market, {})
    assert not r["enough"] and r["rows"] == [] and "樣本不足" in r["note"]
    _, _, page = _req(base + "/signals?days=0", c)
    sec = page.split("<h3>來源錯誤率</h3>")[1].split("</section>")[0]
    assert 'id="src-insufficient"' in sec and "樣本不足" in sec and 'id="src-rank"' not in sec and "%" not in sec
    ids = _rumor_ids(app)
    _mark(base, c, ids["傳聞甲：某廠 Tandem OLED 筆電"], "refuted")
    _mark(base, c, ids["傳聞乙：某廠 2.8K 120Hz 面板"], "confirmed")
    r = signals.source_errors(app.snap.market, app.state.rumor_reviews())
    assert r["enough"] and r["total"] == 2
    assert [(x["src"], x["marked"], x["refuted"], x["rate_txt"], x["small"]) for x in r["rows"]] == [("謠言網", 2, 1, "50%", True)]
    assert {x["src"] for x in r["no_mark"]} == {"小道週刊"}  # 沒標記的來源不列比率
    _, _, page = _req(base + "/signals?days=0", c)
    tbl = page.split('id="src-rank"')[1].split("</table>")[0]
    assert "謠言網" in tbl and "50%" in tbl and "小道週刊" not in tbl and "樣本少" in tbl


# ---------------------------------------------------------------- I97 類似機型提示

def test_i97_hints_without_changing_data(site):
    app, cfg, base, c, tmp = site
    assert app.snap.records["Alpha|Book 14"].spec.sdr_nits == 400  # 既有更正已套用
    before = {k: r.model_dump_json() for k, r in app.snap.records.items()}
    hints = web.correction_hints(app.snap)
    got = {(h["key"], h["field"]): h for h in hints}
    assert set(got) == {("Alpha|Book 16", "sdr_nits"), ("Bravo|Kilo 14", "sdr_nits")}
    assert "同品牌" in got[("Alpha|Book 16", "sdr_nits")]["why"] and "同系列（book）" in got[("Alpha|Book 16", "sdr_nits")]["why"]
    assert "同欄位原值相同" in got[("Alpha|Book 16", "sdr_nits")]["why"]
    why_b = "、".join(got[("Bravo|Kilo 14", "sdr_nits")]["why"])
    assert "同面板料號（XP140A）" in why_b and "相近" in why_b and "同品牌" not in why_b
    _, _, page = _req(base + "/corrections", c)
    hs = page.split('id="hints"')[1]
    assert "Alpha Book 16" in hs and "Bravo Kilo 14" in hs and "Cyan Lima 15" not in hs and "Alpha Zeta 13" not in hs
    assert "300 → 400" in hs
    assert "不會自動套用" in hs
    # 未確認前資料不變：看提示不寫入任何東西
    app.rebuild()
    assert app.snap.records["Alpha|Book 16"].spec.sdr_nits == 300 and app.snap.records["Bravo|Kilo 14"].spec.sdr_nits == 305
    assert {k: r.model_dump_json() for k, r in app.snap.records.items() if k != "Alpha|Book 14"} == \
           {k: v for k, v in before.items() if k != "Alpha|Book 14"}
    assert app.state.pending() == [] and not list((tmp / "state" / "corrections").glob("*.csv"))
    # 其他機型已人工更正同欄位，就不再提示
    rules = [{"key": "Alpha|Book 14", "field": "sdr_nits", "old": 300, "new": 400, "old_known": True}]
    recs = [r.model_copy(deep=True) for r in app.snap.records.values()]
    for r in recs:
        if r.key == "Alpha|Book 16":
            r.field_sources["sdr_nits"] = corrections.FieldSource(source="x", conf=Confidence.A, at=NOW, kind="manual")
    assert {h["key"] for h in corrections.rule_hints(rules, recs)} == {"Bravo|Kilo 14"}


# ---------------------------------------------------------------- I50 更正預覽

def test_i50_preview_lists_stats_and_cancel_keeps_stats(site):
    app, cfg, base, c, tmp = site
    key = "Alpha|Book 16"
    rank_before = [(r["k"], r["v"]) for r in web.rank_rows(app.snap, "sdr_nits")]
    rec_before = app.snap.records[key].model_dump_json()
    code, j = _api(base, c, "/api/correct", {"key": key, "values": {"sdr_nits": "420"}, "note": "虛構實測", "preview": True})
    assert code == 200 and j["preview"] and "預覽" in j["message"]
    st = "\n".join(j["stats"])
    assert "「SDR 亮度」欄位" in st and "排行榜 /rank：SDR 亮度" in st and "查找 /search" in st and "並排比較 /compare" in st
    assert "週報" in st and "市場訊號" in st
    assert j["changes"][0]["f"] == "sdr_nits"
    # 預覽不寫入：沒有 pending、沒有 CSV、資料與排行不變
    assert app.state.pending() == [] and not list((tmp / "state" / "corrections").glob("*.csv"))
    assert app.snap.records[key].model_dump_json() == rec_before
    assert [(r["k"], r["v"]) for r in web.rank_rows(app.snap, "sdr_nits")] == rank_before
    # /corrections 預覽表單
    _, _, page = _req(base + "/corrections?pk=" + urllib.parse.quote(key) + "&pf=sdr_nits&pv=420", c)
    imp = page.split('id="impact"')[1].split("</ul>")[0]
    assert "SDR 亮度" in imp and "排行榜" in imp
    assert app.state.pending() == []
    # 改尺寸會影響像素密度排行
    code, j = _api(base, c, "/api/correct", {"key": key, "values": {"size_inch": "15"}, "note": "n", "preview": True})
    assert "像素密度" in "\n".join(j["stats"])
    # 取消更正：真的送出再撤回，統計回到原樣
    code, j = _api(base, c, "/api/correct", {"key": key, "values": {"sdr_nits": "420"}, "note": "虛構實測"})
    assert code == 200 and app.snap.records[key].spec.sdr_nits == 420
    code, _ = _api(base, c, "/api/withdraw", {"csv": j["csv"]})
    assert code == 200
    assert app.snap.records[key].spec.sdr_nits == 300
    assert [(r["k"], r["v"]) for r in web.rank_rows(app.snap, "sdr_nits")] == rank_before
