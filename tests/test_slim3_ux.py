"""瘦身 3（12-29 UX 攻擊 panel-radar-0087、裁定 judge-0006）：功能一個不少，重排、合併、收起來。
全部用虛構資料，不需網路與金鑰。"""
import json
import re
import threading
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from panel_radar import signals, verify, web
from panel_radar.db import DB, utcnow
from panel_radar.schema import Extraction, PanelSpec, RawArticle

ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / "src/panel_radar"
APP_JS = PKG / "web_static/app.js"


class NR(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


OP = urllib.request.build_opener(NR)


def _req(base, path, cookie=None, data=None, headers=None):
    h = dict(headers or {})
    if cookie:
        h["Cookie"] = cookie
    if data is not None:
        h.setdefault("Origin", base)
    try:
        r = OP.open(urllib.request.Request(base + path, data=data, headers=h), timeout=30)
        return r.status, dict(r.headers), r.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read().decode("utf-8")


def _api(base, path, obj, cookie):
    code, _, body = _req(base, path, cookie, json.dumps(obj).encode(), {"Content-Type": "application/json", "X-DI": "1"})
    return code, json.loads(body or "{}")


def _art(url, title, body):
    return RawArticle(url=url, title=title, source="S", source_type="official", content=body, published=datetime.now(timezone.utc))


def _db(path, rumors=0):
    db = DB(path)
    for i in range(3):
        a = _art(f"https://fake.example/m{i}", f"Fakebrand Alpha{i} laptop", f"Fakebrand Alpha{i} has a 14-inch OLED panel at 120Hz.")
        verify.ingest(db, [(a, Extraction(relevant=True, panels=[PanelSpec(brand="Fakebrand", model=f"Alpha{i}", size_inch=14,
                                                                            panel_tech="OLED", refresh_hz=120,
                                                                            evidence={"refresh_hz": "120Hz"})]), [])])
    for i in range(rumors):  # 到期的 D 傳聞（signals 的 industry 事件）
        db.add_event("industry", "rumor", {"title": f"虛構傳聞{i}", "note": f"某廠虛構傳聞 {i}"}, confidence="D",
                     source_url=f"https://rumor.example/{i}", source_name="虛構謠言網")
    db.conn.execute("UPDATE events SET created_at = ? WHERE category = 'industry'", ((utcnow() - timedelta(days=60)).isoformat(),))
    db.mark_reported([e["id"] for e in db.unreported_events()])
    db.conn.execute("UPDATE events SET reported_at = ?", ((utcnow() - timedelta(days=1)).isoformat(),))
    db.conn.commit()
    db.close()


@pytest.fixture
def site(tmp_path):
    _db(tmp_path / "panel-radar.sqlite", rumors=23)
    (tmp_path / "corr").mkdir()
    cfg = {"report": {"database": str(tmp_path / "panel-radar.sqlite"), "output_dir": str(tmp_path / "out")},
           "corrections_dir": str(tmp_path / "corr"), "corrections": [], "price": {}}
    st = web.Settings(repo_dir=tmp_path, state_dir=tmp_path / "state", password="fake-pass", cookie_secure=False)
    app = web.App(st, cfg)
    app.rebuild()
    srv = ThreadingHTTPServer(("127.0.0.1", 0), web.make_handler(app))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    _, h, _ = _req(base, "/login", data=b"password=fake-pass")
    yield app, base, h.get("Set-Cookie", "").split(";")[0], tmp_path
    srv.shutdown()


# ---------- DI-114：立即更新的結果講清楚 ----------

def test_di114_update_reply_has_note_and_versions(site):
    app, base, c, _ = site
    code, j = _api(base, "/api/update", {}, c)
    assert code == 200 and j["ok"] and j["message"] == "已是最新版"
    assert "WEB_GIT_SYNC=0" in j["note"] and "code_changed" in j and "before" in j and "remote" in j
    _, _, st = _req(base, "/status", c)
    assert 'id="unote"' in st and 'id="uver"' in st and 'data-commit=' in st
    js = APP_JS.read_text(encoding="utf-8")
    blk = js[js.index("// DI-114（12-29）"):]
    blk = blk[:blk.index("// DI-113（12-29）：我的設定。")]
    assert "j.note" in blk and "nt.hidden=false" in blk and "'err'" in blk  # note 另起一行、失敗用錯誤樣式
    assert "/version.json" in blk and "120000" in blk and "location.reload()" in blk  # 有新程式時等網頁重開（最多 2 分鐘）


def test_di114_git_sync_reports_remote(tmp_path):
    import subprocess
    up = tmp_path / "up"; up.mkdir()
    def git(*a, cwd=up):
        return subprocess.run(["git", *a], cwd=cwd, capture_output=True, text=True, check=True).stdout.strip()
    git("init", "-q", "-b", "main"); git("config", "user.email", "x@example.com"); git("config", "user.name", "x")
    (up / "data").mkdir(); (up / "data/a.txt").write_text("1"); git("add", "."); git("commit", "-qm", "1")
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", str(up), str(clone)], check=True)
    r = web.git_sync(clone, tmp_path / "state")
    assert r["remote"] and r["remote"] == r["commit"] and not r["changed"]
    (up / "data/a.txt").write_text("2"); git("commit", "-qam", "2")
    r = web.git_sync(clone, tmp_path / "state")
    assert r["changed"] and r["remote"] == git("rev-parse", "--short=7", "HEAD")


# ---------- DI-112：訊號頁先看到訊號；傳聞對答案收起來、10 則一頁 ----------

def test_di112_signals_first_and_review_folded(site):
    app, base, c, _ = site
    _, _, page = _req(base, "/signals?days=0", c)
    body = page.split('id="sigform"')[1]
    assert body.index('class="list sigs"') < body.index('id="rumor-review"')  # 訊號列表在前
    sec = body.split('id="rumor-review"')[1].split("</section>")[0]
    assert sec.lstrip(">").startswith("<details") and "<details open" not in sec[:20]  # 預設收起
    assert "閉環" not in page and "調參數" not in page
    od = signals.overdue(app.snap.market, app.state.rumor_reviews())
    assert len(od) == 23
    assert sec.count('class="small" name="mark" value="confirmed"') == 10  # 一頁 10 則
    assert "第 1／3 頁" in sec and "rvp=2" in sec
    assert "23 則傳聞已經到期還沒對答案" in body.split('class="list sigs"')[0]  # 列表上方一行入口
    _, _, p3 = _req(base, "/signals?days=0&rvp=3", c)
    s3 = p3.split('id="rumor-review"')[1].split("</section>")[0]
    assert "<details open" in s3 and s3.count('value="confirmed"') == 3 and "rvp=2" in s3
    # 所有到期傳聞都翻得到（以前只列 50 則）
    seen = set()
    for n in (1, 2, 3):
        _, _, pp = _req(base, f"/signals?days=0&rvp={n}", c)
        seen |= set(re.findall(r'data-sid="(\d+)"', pp.split('id="rumor-review"')[1]))
    assert len(seen) == 23


def test_di112_default_period_is_7_days(site):
    app, base, c, _ = site
    _, _, page = _req(base, "/signals", c)
    sel = page.split('name="days"')[1].split("</select>")[0]
    assert re.search(r'<option value="7" selected>', sel) and "近 30 天" in sel and "不限" in sel


# ---------- DI-095 補修：列表、表格、首頁也標「寄出時 N」 ----------

def _site_with_sent(tmp_path, subject):
    _db(tmp_path / "panel-radar.sqlite")
    db = DB(tmp_path / "panel-radar.sqlite")
    db.conn.execute("INSERT INTO runs (stage, started, finished, stats) VALUES ('report', ?, ?, ?)",
                    (utcnow().isoformat(), utcnow().isoformat(), json.dumps({"subject": subject}, ensure_ascii=False)))
    db.conn.commit(); db.close()
    (tmp_path / "corr").mkdir()
    cfg = {"report": {"database": str(tmp_path / "panel-radar.sqlite"), "output_dir": str(tmp_path / "out")},
           "corrections_dir": str(tmp_path / "corr"), "corrections": [], "price": {}}
    app = web.App(web.Settings(repo_dir=tmp_path, state_dir=tmp_path / "state", password="fake-pass", cookie_secure=False), cfg)
    app.rebuild()
    srv = ThreadingHTTPServer(("127.0.0.1", 0), web.make_handler(app))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    _, h, _ = _req(base, "/login", data=b"password=fake-pass")
    return app, srv, base, h.get("Set-Cookie", "").split(";")[0]


def test_di095_lists_show_sent_number(tmp_path):
    from panel_radar import archive
    assert archive.sent_new_count("新機 132・更新 57・平台 1") == 132 and archive.sent_new_count("") is None
    app, srv, base, c = _site_with_sent(tmp_path, "[T] 2026-12-28｜新機 9・更新 0・平台 0・產線 0・傳聞 0")
    try:
        iss = app.snap.issues[0]
        assert iss["counts"]["new"] == 3 and iss["sent_new"] == 9
        _, _, page = _req(base, "/issues", c)
        each = page.split("<h2>每一期</h2>")[1]
        assert "新機 3" in each and "（寄出時 9）" in each
        _, _, home = _req(base, "/", c)
        recent = home.split("<h2>最近幾期</h2>")[1]
        assert "（寄出時 9）" in recent
    finally:
        srv.shutdown()


def test_di095_no_note_when_same(tmp_path):
    app, srv, base, c = _site_with_sent(tmp_path, "[T] 2026-12-28｜新機 3・更新 0・平台 0・產線 0・傳聞 0")
    try:
        _, _, page = _req(base, "/issues", c)
        assert "（寄出時" not in page.split("<h2>每一期</h2>")[1].split("</ul>")[0]
    finally:
        srv.shutdown()


# ---------- DI-116：設定集中一頁；跳轉鈕和查找分開、44px；指令面板跟著選單 ----------

def test_di116_settings_page_collects_everything(site):
    app, base, c, _ = site
    assert any(n["href"] == "/settings" for n in web.NAV_ALL)
    code, _, page = _req(base, "/settings", c)
    assert code == 200
    body = page.split("<main>")[1].split("</main>")[0]
    for need in ('class="small uiset" data-k="fs"', 'data-k="dn"', 'id="navcfgbox"', 'action="/watch/mute"',
                 'id="prefsbox"', 'id="prefsimport"', 'href="/api/prefs?download=1"', 'action="/logout-all"'):
        assert need in body, need
    _, _, home = _req(base, "/", c)
    assert '<details class="mutebox" id="mute">' in home and 'href="/settings#mute"' in home  # 首頁留捷徑、收起來
    foot = home.split("<footer")[1].split("</footer>")[0]
    assert 'href="/settings"' in foot and 'data-k="fs"' in foot and 'id="navall"' in foot  # 頁尾字級照舊可切換
    _, _, st = _req(base, "/status", c)
    assert 'id="to-settings"' in st and 'id="update"' in st and 'action="/logout-all"' not in st
    # 靜音後回到設定頁
    code, h, _ = _req(base, "/watch/mute", c, b"brand=Fakebrand&on=1&back=/settings%23mute",
                      {"Content-Type": "application/x-www-form-urlencoded"})
    assert code == 303 and h["Location"].startswith("/settings") and app.state.muted_brands() == ["Fakebrand"]


def test_di116_palette_button_and_pages():
    base_html = (PKG / "templates/web/base.html").read_text(encoding="utf-8")
    btn = base_html.split('id="palbtn"')[1].split("</button>")[0]
    assert "跳轉" in btn and "⌕" not in btn  # 不再和「⌕ 查找」同一個符號
    css = (PKG / "web_static/app.css").read_text(encoding="utf-8")
    assert ".palbtn{min-height:44px;min-width:44px}" in css
    js = APP_JS.read_text(encoding="utf-8")
    assert "NAVCFG.get();base=o.order.map" in js and "PAGE_EXTRA" in js and "['設定','/settings']" in js


@pytest.mark.skipif(not __import__("shutil").which("node"), reason="沒有 node")
def test_di116_settings_js_runs():
    import subprocess
    out = subprocess.run(["node", str(ROOT / "tests/js/fake_dom_run.js"), str(APP_JS), "toast", "navall", "navcfgbox", "prefsbox"],
                         capture_output=True, text=True, timeout=60).stdout
    assert out.startswith("OK"), out


# ---------- DI-109：Excel 平台適配 ----------

def test_di109_platform_sheet(tmp_path):
    import openpyxl
    from panel_radar import report
    db = DB(tmp_path / "x.sqlite")
    items = []
    for i, (hz, gpu, vrr) in enumerate([(None, None, None), (165, "NVIDIA GeForce RTX 5070", ["G-SYNC"])]):
        a = _art(f"https://fake.example/p{i}", f"Fakebrand Gamer{i} laptop", f"Fakebrand Gamer{i} 16-inch OLED {hz or ''}Hz.")
        sp = PanelSpec(brand="Fakebrand", model=f"Gamer{i}", size_inch=16, panel_tech="OLED", refresh_hz=hz, gpu=gpu, vrr_tech=vrr,
                       evidence={"refresh_hz": f"{hz}Hz"} if hz else {})
        items.append((a, Extraction(relevant=True, panels=[sp]), []))
    verify.ingest(db, items)
    db.mark_reported([e["id"] for e in db.unreported_events()])
    _, _, xlsx, _ = report.build_report(db, {"schedule": {"timezone": "Asia/Taipei"}, "report": {"output_dir": str(tmp_path)}})
    ws = openpyxl.load_workbook(xlsx)["平台適配"]
    assert "✓＝" in ws["A1"].value and "?＝文章沒寫" in ws["A1"].value and "—＝不適用" in ws["A1"].value
    hdr = [c.value for c in ws[2]]
    assert hdr[:4] == ["範圍", "品牌", "機型", "螢幕"] and ws.auto_filter.ref.startswith("A2:")
    rows = list(ws.iter_rows(min_row=3, values_only=True))
    assert len(rows) == 2
    screens = [r[3] for r in rows]
    assert "16 OLED" in screens and not any(str(x).endswith(" Hz") or str(x) == "Hz" or str(x).endswith("OLED Hz") for x in screens)
    assert rows[0][2] == "Gamer1"  # 有判斷結果的排前面，五項全 ? 的排後面


# ---------- DI-111：名詞解釋只有一份；DI-117：平台縮寫在信裡列得出來 ----------

def test_di111_one_glossary_nothing_lost():
    from panel_radar import analytics
    assert web.GLOSSARY is analytics.TERMS and analytics.GLOSSARY == dict(analytics.TERMS)
    names = [t for t, _ in analytics.TERMS]
    old_web = ["OLED", "Tandem OLED（雙層 OLED）", "Mini LED", "LCD 與 IPS", "LTPO", "IGZO（氧化物背板）", "刷新率（Hz）",
               "VRR（可變刷新率）", "亮度（nits）", "色域（sRGB、DCI-P3、Adobe RGB）", "色準 ΔE", "對比", "PWM 調光",
               "PPI（像素密度）", "面板料號", "EDID", "可信度 A～E", "傳聞證實"]
    old_mail_only = ["DC 調光", "LRR", "DPST", "OPST", "PSR／Panel Replay", "MUX／Advanced Optimus", "Intel Evo", "Copilot+ PC", "G8.6 世代線"]
    assert all(n in names for n in old_web + old_mail_only) and len(set(names)) == len(names)
    text = " ".join(d for _, d in analytics.TERMS)
    assert "一般人" not in text and "足夠" not in text  # 不寫消費者口吻
    assert all(n in analytics.GLOSSARY for n in analytics.TERM_NEEDLES)


def test_di117_platform_terms_found_in_mail_text():
    from panel_radar import analytics
    got = [t for t, _ in analytics.glossary_for("支援 Intel LRR、DPST 與 PSR，OLED 400 nits")]
    assert "LRR" in got and "DPST" in got and "PSR／Panel Replay" in got and "OLED" in got and "亮度（nits）" in got
    assert got == [t for t, _ in analytics.TERMS if t in got]  # 順序照名詞表


def test_di111_model_terms_folded(site):
    app, base, c, _ = site
    import urllib.parse
    key = next(iter(app.snap.records))
    _, _, page = _req(base, "/model?k=" + urllib.parse.quote(key, safe=""), c)
    assert '<details class="termsbox"><summary><h2 id="terms">這頁用到的名詞' in page and "點一下看解釋" not in page


# ---------- DI-106：信瘦到 Gmail 不截斷（約 102 KB），完整清單在 Excel／網頁版 ----------

def _big_db(path, n=150):
    db = DB(path)
    items = []
    for i in range(n):
        a = _art(f"https://fake.example/big/{i}", f"Fakebrand Big{i} laptop",
                 f"Fakebrand Big{i} has a 16-inch OLED 2560x1600 panel at 240Hz, 500 nits, DCI-P3 100%.")
        sp = PanelSpec(brand=f"Brand{i % 9}", model=f"Big {i}", size_inch=[13.3, 14, 15.6, 16, 18][i % 5], panel_tech="OLED",
                       res_w=2560, res_h=1600, refresh_hz=240, sdr_nits=500, dci_p3_pct=100,
                       evidence={"refresh_hz": "240Hz", "res_w": "2560x1600", "res_h": "2560x1600", "sdr_nits": "500 nits",
                                 "dci_p3_pct": "DCI-P3 100%"})
        items.append((a, Extraction(relevant=True, panels=[sp]), []))
    verify.ingest(db, items)
    for i in range(30):
        db.add_event("industry", "announcement", {"title": f"虛構產業消息 {i}", "note": f"某虛構面板廠的消息 {i}，" * 3}, "C",
                     f"https://news.example/{i}", "虛構新聞")
    db.conn.commit()
    return db


def test_di106_mail_under_gmail_clip_and_nothing_lost(tmp_path):
    import openpyxl
    from panel_radar import report
    db = _big_db(tmp_path / "big.sqlite", 150)
    ctx, html, xlsx, ids = report.build_report(db, {"schedule": {"timezone": "Asia/Taipei", "cadence": "weekly"},
                                                    "report": {"output_dir": str(tmp_path)}})
    size = len(html.encode("utf-8"))
    assert size < 100_000, size  # Gmail 約 102 KB 截斷
    assert 'class="d-only"' not in html and 'class="m-only"' not in html  # 電腦、手機同一份
    assert html.count('style="') < 120  # 樣式改成 class，不再每一格 inline
    assert len(ctx["new_panels"]) == 150 and ctx["compare_mail_n"] == 12
    assert "全部 150 筆：附件 Excel「比較表」" in html and "全部 150 筆：附件 Excel「本週明細」" in html
    # 收起來的都還在：Excel 比較表有全部機型、本週明細全部選配都在
    wb = openpyxl.load_workbook(xlsx)
    cmp_text = " ".join(str(c.value) for row in wb["比較表"].iter_rows() for c in row if c.value)
    assert all(f"Big {i}" in cmp_text for i in range(150))
    detail = [r for r in wb["本週明細"].iter_rows(min_row=2, values_only=True) if r[0] == "新機"]
    assert len(detail) == 150
    assert "名詞" in wb.sheetnames and wb["名詞"].max_row - 1 >= 27
    # 信頭直接列出要注意的項目，不用捲到文末
    h = ctx["health"]
    bad = [c["name"] for c in h["ops"] + h["quality"] if c["level"] != "ok"]
    head = html.split("系統狀態：")[1].split("</div>")[0]
    assert all(b in head for b in bad)
    db.close()


def test_di106_more_links_use_web_issue(tmp_path, monkeypatch):
    from panel_radar import report
    monkeypatch.setenv("WEB_URL", "https://nas.example.ts.net:8447")
    db = _big_db(tmp_path / "big.sqlite", 30)
    ctx, html, _, _ = report.build_report(db, {"schedule": {"timezone": "Asia/Taipei"}, "report": {"output_dir": str(tmp_path)}})
    assert ctx["web_issue"] == f"https://nas.example.ts.net:8447/issue/{ctx['date']}"
    assert f'href="https://nas.example.ts.net:8447/issue/{ctx["date"]}#new"' in html
    assert 'href="https://nas.example.ts.net:8447/howto#glossary"' in html or not ctx["glossary"]
    db.close()


def test_di111_mail_glossary_is_a_line_and_excel_sheet(tmp_path):
    from panel_radar import report
    db = _big_db(tmp_path / "big.sqlite", 5)
    ctx, html, xlsx, _ = report.build_report(db, {"schedule": {"timezone": "Asia/Taipei"}, "report": {"output_dir": str(tmp_path)}})
    assert ctx["glossary"] and "名詞小辭典" not in html and "這期用到的名詞：" in html and "Excel「名詞」" in html
    import openpyxl
    ws = openpyxl.load_workbook(xlsx)["名詞"]
    rows = list(ws.iter_rows(min_row=2, values_only=True))
    used = {t for t, _ in ctx["glossary"]}
    assert {r[0] for r in rows if r[2] == "本期"} == used and len(rows) == len(__import__("panel_radar.analytics").analytics.TERMS)
    db.close()


# ---------- DI-118、DI-119（自己找到的）：拿掉口號、信尾寫清楚哪些是 AI 寫的 ----------

def test_di118_119_plain_words():
    howto = (PKG / "templates/web/howto.html").read_text(encoding="utf-8")
    assert "2 分鐘" not in howto and "15 分鐘" not in howto and "<b>每天：</b>" in howto
    mail = (PKG / "templates/report.html.j2").read_text(encoding="utf-8")
    assert "agent" not in mail and "由 AI 依本期資料寫成" in mail
