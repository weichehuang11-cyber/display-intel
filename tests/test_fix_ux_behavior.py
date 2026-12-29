"""步驟 4 行為修正（12-29 UX 攻擊 display-intel-0087、裁定 judge-0006）：DI-107、DI-091 補修、DI-108、DI-115、DI-113。
全部用虛構資料，不需網路與金鑰。"""
from datetime import datetime, timedelta, timezone

from display_intel import analytics, report, verify
from display_intel.db import DB, utcnow
from display_intel.schema import Confidence, Extraction, PanelSpec, RawArticle


def _art(i, tag="x"):
    return RawArticle(url=f"https://fake.example/{tag}/{i}", title=f"Fakebrand Model{tag}{i} laptop", source="S",
                      source_type="official", content=f"Fakebrand Model{tag}{i} has a 14-inch OLED panel.",
                      published=datetime.now(timezone.utc))


def _ingest(db, n, tag, tech="OLED"):
    items = []
    for i in range(n):
        ex = Extraction(relevant=True, panels=[PanelSpec(brand="Fakebrand", model=f"Model{tag}{i}", size_inch=14,
                                                         panel_tech=tech if i % 2 == 0 else "IPS LCD")])
        items.append((_art(i, tag), ex, []))
    verify.ingest(db, items)


def _send(db, cfg):
    """模擬一次真的寄出：標記已報告＋寫 runs 的 report 紀錄（有主旨）。"""
    ctx, _, _, ids = report.build_report(db, cfg)
    db.mark_reported(ids)
    db.log_run("report", utcnow(), {"events": len(ids), "subject": ctx["subject"]})
    db.conn.commit()
    return ctx


def _cfg(tmp_path):
    return {"schedule": {"timezone": "Asia/Taipei", "cadence": "weekly"},
            "report": {"output_dir": str(tmp_path), "subject_prefix": "[T]"}}


# ---------- DI-107：同一封信裡「本週新機」只有一個數字 ----------

def test_di107_wow_uses_same_new_models_as_header(tmp_path):
    db = DB(tmp_path / "x.sqlite")
    cfg = _cfg(tmp_path)
    _ingest(db, 3, "a")
    _send(db, cfg)
    _ingest(db, 25, "b")
    ctx, html, _, _ = report.build_report(db, cfg)
    wow = {w["metric"]: w for w in ctx["wow"]}
    assert ctx["kpis"][0]["value"] == wow["新機型數"]["now"] == "25"
    assert wow["新機型數"]["prev"] == "3"  # 上一期＝上次寄出的那批，不是 first_seen 滾動
    assert wow["新機型數"]["arrow"] == "" and "樣本太少" in wow["新機型數"]["delta"]  # 上期只有 3 款不畫箭頭
    # OLED 占比和信頭卡片同一批
    head = {k["label"]: k["value"] for k in ctx["kpis"]}
    assert head["OLED 占比"] == wow["OLED 占比"]["now"]
    # 期間文字寫真正的起點（上次寄出之後），不是固定往前 7 天
    assert "上次寄出" in ctx["period"] and "過去 7 天" not in ctx["period"]
    assert "▲ +22" not in html
    db.close()


def test_di107_arrow_only_with_enough_models(tmp_path):
    db = DB(tmp_path / "x.sqlite")
    cfg = _cfg(tmp_path)
    _ingest(db, 22, "a")
    _send(db, cfg)
    _ingest(db, 30, "b")
    ctx, _, _, _ = report.build_report(db, cfg)
    wow = {w["metric"]: w for w in ctx["wow"]}
    assert wow["新機型數"]["now"] == "30" and wow["新機型數"]["prev"] == "22"
    assert wow["新機型數"]["arrow"] == "▲" and wow["新機型數"]["delta"] == "+8"
    # 技術提及率的本期也是同一批
    oled = next(m for m in ctx["mentions"] if m["feature"] == "OLED")
    assert oled["count"] == 15 and oled["share"] == "50%"
    db.close()


def test_di107_counts_models_not_screen_options():
    now = utcnow()
    from display_intel.schema import PanelRecord

    def rec(key, model, res_w, seen):
        return PanelRecord(key=key, spec=PanelSpec(brand="Fakebrand", model=model, size_inch=16, res_w=res_w, res_h=1200),
                           confidence=Confidence.B, source_url="https://fake.example/" + key, source_name="虛構",
                           first_seen=seen, last_updated=seen)
    cur = [rec("a1", "Omen 16", 1920, now), rec("a2", "Omen 16", 2560, now), rec("b", "Envy 16", 1920, now)]
    prev = [rec("c", "Spectre 16", 1920, now - timedelta(days=8))]
    w = {x["metric"]: x for x in analytics.week_over_week([], now - timedelta(days=7), cur=cur, prev=prev)}
    assert w["新機型數"]["now"] == "2"  # 同一款兩種螢幕算一款，和信頭卡片一致


def test_di107_web_labels_are_rolling_7_days():
    from pathlib import Path
    import display_intel
    t = (Path(display_intel.__file__).parent / "templates/web/analysis.html").read_text()
    sec = t.split('id="wow"')[1].split("</details>")[0]
    assert "<th>最近 7 天</th><th>前 7 天</th>" in sec and "<th>本週</th>" not in sec


# ---------- DI-091 補修：品牌欄寫系列名或公司名的舊更正，拆分後仍對得到 ----------

class _R:
    def __init__(self, spec):
        self.spec, self.field_sources = spec, {}


def test_di091_lg_philips_not_split_and_old_correction_matches():
    from display_intel import corrections, extract
    assert extract._split_brand_field("LG PHILIPS", "Lp154wp1") == ("LG PHILIPS", "Lp154wp1")
    s = extract.normalize_identity(PanelSpec(brand="LG PHILIPS", model="Lp154wp1"))
    c = {"brand": "LG PHILIPS", "model": "Lp154wp1", "set": {}, "match": {}}
    assert corrections.matches(c, _R(s))


def test_di091_value_correction_still_matches_after_split():
    from display_intel import corrections, extract
    s = extract.normalize_identity(PanelSpec(brand="Lenovo ThinkPad", model="X1 Carbon"))
    assert (s.brand, s.model) == ("Lenovo", "ThinkPad X1 Carbon")
    for brand, model in [("Lenovo ThinkPad", "X1 Carbon"), ("Lenovo", "ThinkPad X1 Carbon")]:  # 拆分前、後的寫法都要對到
        c = {"brand": brand, "model": model, "set": {"refresh_hz": 120}, "match": {}}
        assert corrections.matches(c, _R(s)), (brand, model)
    other = {"brand": "Lenovo", "model": "ThinkPad X1 Yoga", "set": {"refresh_hz": 120}, "match": {}}
    assert not corrections.matches(other, _R(s))  # 別款不會被誤對


# ---------- DI-108：網頁版首頁、狀態頁和週報信同一份系統健康與資料查核 ----------

def _site(tmp_path):
    import threading
    from http.server import ThreadingHTTPServer
    from display_intel import web
    db = DB(tmp_path / "intel.sqlite")
    _ingest(db, 3, "a")
    db.log_run("collect", utcnow() - timedelta(days=9), {"sources": {"A": 1}})  # 9 天前蒐集過：運作狀況有「要注意」
    db.conn.commit(); db.close()
    (tmp_path / "corr").mkdir()
    cfg = {"report": {"database": str(tmp_path / "intel.sqlite"), "output_dir": str(tmp_path / "out")},
           "corrections_dir": str(tmp_path / "corr"),
           "corrections": [{"brand": "Nobrand", "model": "Ghost 1", "set": {"refresh_hz": 120}}], "price": {}}
    st = web.Settings(repo_dir=tmp_path, state_dir=tmp_path / "state", password="fake-pass", cookie_secure=False)
    app = web.App(st, cfg)
    app.rebuild()
    srv = ThreadingHTTPServer(("127.0.0.1", 0), web.make_handler(app))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return app, srv, f"http://127.0.0.1:{srv.server_address[1]}", cfg


def _get(base, path, cookie=None):
    import urllib.request, urllib.error

    class NR(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **k):
            return None
    op = urllib.request.build_opener(NR)
    h = {"Cookie": cookie} if cookie else {}
    try:
        r = op.open(urllib.request.Request(base + path, headers=h), timeout=20)
        return r.status, dict(r.headers), r.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read().decode("utf-8")


def _login(base):
    import urllib.request, urllib.error

    class NR(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **k):
            return None
    op = urllib.request.build_opener(NR)
    try:
        op.open(urllib.request.Request(base + "/login", data=b"password=fake-pass", headers={"Origin": base}), timeout=20)
    except urllib.error.HTTPError as e:
        return e.headers.get("Set-Cookie", "").split(";")[0]


def test_di108_home_and_status_show_mail_checks(tmp_path):
    from display_intel import health
    app, srv, base, cfg = _site(tmp_path)
    try:
        ck = app.snap.checks
        assert ck and ck["level"] != "ok"
        # 同一份資料，信的 health.build 和網頁的結論相同
        db = DB(tmp_path / "state" / "view.sqlite")
        mail = health.build(db, cfg, utcnow(), db.all_panels(), 7)
        db.close()
        assert mail["level"] == ck["level"] and mail["summary"] == ck["summary"]
        c = _login(base)
        _, _, home = _get(base, "/", c)
        top = home.split('<h1 class="morning">')[1]
        assert top.index('id="health"') < top.index("本期 3 個重點" if "本期 3 個重點" in top else "</div>")  # 第一屏
        hb = home.split('id="health"')[1].split("</div>")[0]
        assert "系統正常" not in hb and ("要留意" in hb or "有問題" in hb)
        bad = [x for x in ck["ops"] + ck["quality"] if x["level"] != "ok"]
        for x in bad:
            assert f'href="/status#{x["anchor"]}"' in home and x["name"] in home
        assert "人工更正" in home  # 找不到機型的更正也出現在網頁
        _, _, st = _get(base, "/status", c)
        assert 'id="checks"' in st and "資料正確性" in st and "運作狀況" in st
        for x in ck["ops"] + ck["quality"]:
            assert f'id="{x["anchor"]}"' in st
        assert "最近一次蒐集" in home  # 原本的蒐集時間還在
    finally:
        srv.shutdown()


def test_di108_health_line_merges_checks():
    from display_intel import web
    now = utcnow()
    lr = {"iso": (now - timedelta(hours=3)).isoformat(), "stats": {"sources": {"A": 1, "B": 1}, "source_errors": {"A": True}}}
    checks = {"level": "warn", "ops": [{"name": "新聞來源", "level": "warn", "label": "注意", "detail": "3 個來源本期沒有貢獻資料", "anchor": "check-2"}],
              "quality": [{"name": "原文依據", "level": "ok", "label": "正常", "detail": "", "anchor": "check-3"}]}
    h = web.health_line(lr, {"error": "同步失敗"}, now, checks=checks)
    assert h["level"] == "warn" and [i["name"] for i in h["items"]] == ["新聞來源"]
    assert "1 個來源抓不到" not in h["text"] and "同步失敗" in h["text"]  # 來源數以 checks 為準；NAS 同步那句還在
    assert web.health_line(lr, {}, now)["text"].startswith("系統正常")  # 沒給 checks 照舊


# ---------- DI-115：Excel 規格欄是數字、表頭有單位 ----------

def test_di115_excel_spec_columns_are_numbers_with_units(tmp_path):
    import openpyxl
    db = DB(tmp_path / "x.sqlite")
    cfg = _cfg(tmp_path)
    items = []
    for i, nits in enumerate([800, 1400, 400]):
        a = RawArticle(url=f"https://fake.example/n/{i}", title=f"Fakebrand Bright{i} laptop", source="S", source_type="official",
                       content=f"Fakebrand Bright{i} has a 16-inch OLED panel with {nits} nits and 120Hz.",
                       published=datetime.now(timezone.utc))
        ex = Extraction(relevant=True, panels=[PanelSpec(brand="Fakebrand", model=f"Bright{i}", size_inch=16, panel_tech="OLED",
                                                         sdr_nits=nits, refresh_hz=120,
                                                         evidence={"sdr_nits": f"{nits} nits", "refresh_hz": "120Hz"})])
        items.append((a, ex, []))
    verify.ingest(db, items)
    _, _, xlsx, _ = report.build_report(db, cfg)
    wb = openpyxl.load_workbook(xlsx)
    for name in ("全部面板紀錄", "本週明細"):
        ws = wb[name]
        hdr = [c.value for c in ws[1]]
        assert "SDR 亮度（nits）" in hdr and "尺寸（吋）" in hdr and "刷新率（Hz）" in hdr, name
        col = hdr.index("SDR 亮度（nits）")
        vals = [r[col] for r in ws.iter_rows(min_row=2, values_only=True) if r[col] is not None]
        assert vals and all(isinstance(v, (int, float)) for v in vals), (name, vals)
        assert sorted(vals, reverse=True)[0] == 1400
        hz = [r[hdr.index("刷新率（Hz）")] for r in ws.iter_rows(min_row=2, values_only=True)]
        assert all(isinstance(v, (int, float)) for v in hz if v is not None)
    fs = wb["欄位來源"]
    hdr = [c.value for c in fs[1]]
    rows = [r for r in fs.iter_rows(min_row=2, values_only=True) if r[hdr.index("欄位")] == "SDR 亮度（nits）"]
    assert rows and all(isinstance(r[hdr.index("數值")], (int, float)) for r in rows)
    # 人工更正頁的表頭不動（回信更正靠它解析），而且和其他頁同一種「名稱（單位）」寫法
    from display_intel.corrections import SHEET_COLUMNS
    corr = [c.value for c in wb["人工更正"][3]]
    assert corr[:len(SHEET_COLUMNS)] == [h for h, _ in SHEET_COLUMNS] and "SDR 亮度（nits）" in corr
    db.close()


def test_di115_xl_value_rules():
    assert report._xl(None) is None and report._xl([]) is None and report._xl("") is None
    assert report._xl(True) == "是" and report._xl(1400.0) == 1400.0 and report._xl(["HDR10", "DV"]) == "HDR10、DV"
    assert report.xl_head("sdr_nits") == "SDR 亮度（nits）" and report.xl_head("reflectance_pct") == "反射率 %"
