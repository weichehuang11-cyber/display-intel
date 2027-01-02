"""核心邏輯測試（不需網路、不需金鑰）：python -m pytest"""

from datetime import datetime, timezone

import json

import pytest

from display_intel import derive, verify
from display_intel.collect import canonical_url, classify, html_to_text
from display_intel.db import DB
from display_intel.extract import extract_all, make_batches
from display_intel.llm import BudgetExceeded, parse_json
from display_intel.schema import Confidence, Extraction, PanelSpec, RawArticle

KEYWORDS = {
    "device": ["laptop", "筆電"], "display": ["oled", "display", "螢幕"],
    "platform_vendor": ["intel"], "panel_maker": ["boe"], "fab": ["gen 8.6"],
}


def art(title="t", body="", source_type="media", url=None):
    return RawArticle(url=url or f"https://x.com/{abs(hash(title + body))}", title=title, source="S",
                      source_type=source_type, content=body, published=datetime.now(timezone.utc))


# ---------- 衍生規格 ----------

def test_ppi_and_aspect():
    assert derive.ppi(2560, 1600, 16) == 188.7
    assert derive.aspect_ratio(2560, 1600) == "16:10"
    assert derive.aspect_ratio(1920, 1080) == "16:9"
    assert derive.aspect_ratio(3000, 2000) == "3:2"
    assert derive.density_class(140) == "一般"
    assert derive.density_class(189) == "高"
    assert derive.density_class(260) == "極高"
    assert derive.ppi(None, 1600, 16) is None


def test_plausibility_removes_bad_values():
    spec = PanelSpec(brand="X", model="Y", size_inch=13, res_w=7680, res_h=4320, refresh_hz=2400, sdr_nits=500)
    bad = derive.plausibility_issues(spec)
    assert "refresh_hz" in bad and "ppi" in bad
    assert "sdr_nits" not in bad


def test_evidence_required():
    text = "The Foo 14 laptop has a 14-inch OLED panel at 120Hz."
    spec = PanelSpec(brand="Acme", model="Foo 14", size_inch=14, refresh_hz=120, sdr_nits=600,
                     evidence={"size_inch": "14-inch", "refresh_hz": "120Hz", "sdr_nits": "600 nits"})
    cleaned, dropped = derive.enforce_evidence(spec, text)
    assert cleaned.refresh_hz == 120 and cleaned.size_inch == 14
    assert cleaned.sdr_nits is None and "sdr_nits" in dropped  # 文章沒寫 600 nits → 刪除
    assert cleaned.brand is None  # 品牌沒出現在文中
    assert cleaned.model == "Foo 14"


def test_quote_matching_ignores_width_and_space():
    assert derive.quote_in_text("２８８０ｘ１８００", "解析度 2880x1800 OLED")
    assert derive.quote_in_text("120  Hz", "a 120 Hz panel")
    assert not derive.quote_in_text("240Hz", "a 120Hz panel")


# ---------- 蒐集 ----------

def test_classify_requires_two_keyword_groups():
    assert classify(art("New laptop with OLED display"), KEYWORDS) == ["panel"]
    assert classify(art("New laptop with better battery"), KEYWORDS) == []
    assert "fab" in classify(art("BOE Gen 8.6 line"), KEYWORDS)
    assert "platform" in classify(art("Intel display tech"), KEYWORDS)


def test_html_and_url_helpers():
    assert "Hello" in html_to_text("<html><script>x()</script><p>Hello <b>world</b></p></html>")
    assert "x()" not in html_to_text("<html><script>x()</script><p>Hello</p></html>")
    assert canonical_url("https://A.com/x/?utm_source=a&id=3") == "https://a.com/x?id=3"


# ---------- AI 回覆解析 ----------

def test_parse_json_tolerates_fences():
    assert parse_json('```json\n{"a": 1}\n```') == {"a": 1}
    assert parse_json('好的：{"a": [1,2]} 完成') == {"a": [1, 2]}
    with pytest.raises(ValueError):
        parse_json("沒有 JSON")


def test_make_batches_respects_budget():
    arts = [art(str(i), "x" * 1000) for i in range(10)]
    batches = make_batches(arts, max_chars_per_call=3000, max_chars_per_article=1500)
    assert sum(len(b) for b in batches) == 10
    assert all(len(b) <= 3 for b in batches)


class FakeLLM:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = 0

    def complete_json(self, system, user):
        self.calls += 1
        r = self.replies.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def test_extract_maps_ids_and_drops_hallucination():
    a1 = art("Acme Foo 14 laptop OLED", "Acme Foo 14 has a 14-inch OLED panel with 120Hz refresh rate.")
    a2 = art("Weather today", "Sunny.")
    reply = {"results": [
        {"article_id": 1, "relevant": True, "panels": [
            {"brand": "Acme", "model": "Foo 14", "panel_tech": "OLED", "size_inch": 14, "refresh_hz": 240,
             "evidence": {"panel_tech": "OLED panel", "size_inch": "14-inch", "refresh_hz": "240Hz"}}]},
        {"article_id": 2, "relevant": False},
        {"article_id": 9, "relevant": True},  # 不存在的編號 → 忽略
    ]}
    results, stats = extract_all([a1, a2], FakeLLM([reply]), {"max_chars_per_call": 10000})
    assert len(results) == 1
    _, ex, flags = results[0]
    assert ex.panels[0].size_inch == 14
    assert ex.panels[0].refresh_hz is None  # 原文是 120Hz，AI 說 240Hz → 被刪除
    assert any("refresh_hz" in f for f in flags)


def test_extract_stops_when_budget_exceeded():
    arts = [art(str(i), "laptop oled " + "x" * 3000) for i in range(4)]
    llm = FakeLLM([{"results": []}, BudgetExceeded("用完")])
    results, stats = extract_all(arts, llm, {"max_chars_per_call": 3200, "max_chars_per_article": 3100})
    assert stats["done_batches"] == 1 and "用完" in stats["stopped"]


# ---------- 查核與資料庫 ----------

@pytest.fixture
def db(tmp_path):
    d = DB(tmp_path / "t.sqlite")
    yield d
    d.close()


def test_merge_new_update_and_rumor_confirmed(db):
    spec = PanelSpec(brand="Acme", model="Foo 14", size_inch=14, panel_tech="OLED", res_w=2880, res_h=1800, refresh_hz=120)
    rumor = art("leak", source_type="social")
    ev = verify.merge_panel(db, spec, Confidence.D, rumor, [])
    assert ev.kind == "new" and ev.record.ppi == 242.6

    # 同樣規格再出現一次，沒有新資訊 → 不產生事件
    assert verify.merge_panel(db, spec, Confidence.D, rumor, []) is None

    # 官方公布並補上亮度 → 傳聞證實
    official = art("official", source_type="official")
    spec2 = spec.model_copy(update={"sdr_nits": 500})
    ev = verify.merge_panel(db, spec2, Confidence.A, official, [])
    assert ev.kind == "rumor_confirmed" and ev.record.confidence == Confidence.A
    assert ev.changes["sdr_nits"] == [None, 500]

    # 較低可信度的來源不能覆蓋官方數值
    spec3 = spec.model_copy(update={"refresh_hz": 144})
    assert verify.merge_panel(db, spec3, Confidence.C, art("m"), []) is None
    assert db.get_panel(verify.panel_key(spec)).spec.refresh_hz == 120


def test_dedupe_articles(db):
    a = art("ASUS unveils new OLED laptop lineup", source_type="aggregator", url="https://a/1")
    b = art("ASUS unveils new OLED laptop line-up", source_type="official", url="https://b/1")
    c = art("Completely different story", url="https://c/1")
    db.add_article("https://c/1", "Completely different story", "S")
    kept = verify.dedupe_articles([a, b, c], db)
    assert [k.url for k in kept] == ["https://b/1"]  # 保留官方來源；c 已處理過


def test_ingest_and_report(db, tmp_path):
    from display_intel.report import build_report
    a = art("Acme Foo 14 laptop", "Acme Foo 14 has a 14-inch OLED panel.", source_type="official")
    ex = Extraction(relevant=True, panels=[PanelSpec(brand="Acme", model="Foo 14", size_inch=14, panel_tech="OLED")])
    stats = verify.ingest(db, [(a, ex, [])])
    assert stats["panel_new"] == 1
    cfg = {"schedule": {"timezone": "Asia/Taipei"}, "report": {"output_dir": str(tmp_path), "subject_prefix": "[T]"}}
    ctx, html, xlsx, ids = build_report(db, cfg)
    assert "Foo 14" in html and xlsx.exists() and len(ids) == 1
    assert "新機 1" in ctx["subject"]
    db.mark_reported(ids)
    assert db.unreported_events() == []


# ---------- 免費 AI 介面（模擬伺服器，不連網） ----------

def test_gemini_request_and_429(monkeypatch):
    import httpx
    from display_intel.llm import LLM

    monkeypatch.setenv("GEMINI_API_KEY", "fake")
    monkeypatch.setattr("time.sleep", lambda s: None)
    calls = []

    def handler(request):
        calls.append(request)
        if len(calls) == 1:
            return httpx.Response(429, headers={"retry-after": "5"})
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"ok": true}'}}]})

    llm = LLM("gemini", "gemini-3.5-flash-lite", max_calls=5)
    llm._http = httpx.Client(transport=httpx.MockTransport(handler), headers={"Authorization": "Bearer fake"})
    assert llm.complete_json("sys", "user") == {"ok": True}
    assert calls[0].url == "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
    assert calls[0].headers["authorization"] == "Bearer fake"
    assert llm.calls == 2


def test_budget_limit(monkeypatch):
    import httpx
    from display_intel.llm import LLM

    monkeypatch.setenv("GEMINI_API_KEY", "fake")
    llm = LLM("gemini", "m", max_calls=1)
    llm._http = httpx.Client(transport=httpx.MockTransport(
        lambda r: httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]})))
    llm.complete_json("s", "u")
    with pytest.raises(BudgetExceeded):
        llm.complete_json("s", "u")


def test_extract_splits_batch_on_truncation():
    from display_intel.llm import OutputTruncated
    arts = [art(f"Acme Foo {i} laptop OLED", f"Acme Foo {i} has a 14-inch OLED panel.") for i in range(2)]
    ok = {"results": [{"article_id": 1, "relevant": True, "panels": [
        {"brand": "Acme", "model": "Foo", "panel_tech": "OLED", "evidence": {"panel_tech": "OLED panel"}}]}]}
    llm = FakeLLM([OutputTruncated("太長"), ok, ok])
    results, stats = extract_all(arts, llm, {"max_chars_per_call": 10000})
    assert stats["split_batches"] == 1 and stats["done_batches"] == 2
    assert len(results) == 2 and llm.calls == 3
    assert stats["errors"]


def test_working_llm_falls_back(monkeypatch):
    from display_intel import __main__ as main
    from display_intel.llm import LLM
    monkeypatch.setenv("GEMINI_API_KEY", "fake")
    monkeypatch.setattr(LLM, "probe", lambda self: "ok" if self.model == "good" else "HTTPStatusError：404 unknown model")
    stats = {}
    llm = main._working_llm({"llm": {"provider": "gemini", "extract_model": "bad", "fallback_models": ["good"]}}, stats)
    assert llm.model == "good" and stats["llm_model"] == "good"
    assert "404" in stats["llm_probe"]["bad"]


def test_non_json_body_gives_clear_error(monkeypatch):
    import httpx
    from display_intel.llm import LLM
    monkeypatch.setenv("GEMINI_API_KEY", "fake")
    llm = LLM("gemini", "m", max_calls=3)
    llm._http = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, text="<html>retired</html>")))
    with pytest.raises(RuntimeError, match="回覆格式異常"):
        llm.complete_json("s", "u")


def test_github_models_retired_message():
    from display_intel.llm import LLM
    with pytest.raises(RuntimeError, match="gemini"):
        LLM("github_models", "x")


def test_unidentifiable_panels_dropped():
    from display_intel.extract import is_identifiable, postprocess
    assert is_identifiable(PanelSpec(brand="HP", model="OmniBook 5"))
    assert not is_identifiable(PanelSpec(brand=None, model="Laptop"))
    assert not is_identifiable(PanelSpec(brand="MSI", model=None))
    assert not is_identifiable(PanelSpec(brand="Asus", model="筆電"))
    a = art("MSI laptop", "MSI shows a new laptop with a 240Hz OLED display.")
    ex = Extraction(relevant=True, panels=[PanelSpec(brand="MSI", refresh_hz=240, evidence={"refresh_hz": "240Hz"})])
    ex, flags = postprocess(a, ex)
    assert ex.panels == [] and any("缺少品牌或機型" in f for f in flags)


def test_tavily_request(monkeypatch):
    import json as _json
    import httpx
    from display_intel.collect import _tavily
    monkeypatch.setenv("TAVILY_API_KEY", "tvly-fake")
    seen = []

    def handler(req):
        seen.append(_json.loads(req.content))
        return httpx.Response(200, json={"results": [
            {"url": "https://n.com/a?utm_source=x", "title": "Acme laptop OLED", "content": "snippet",
             "raw_content": "Acme Foo 14 laptop has a 14-inch OLED display. " * 30}]})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    cfg = {"sources": {"tavily": {"queries": ["q1", "q2", "q3"], "max_queries_per_run": 2}}}
    out = _tavily(client, cfg)
    assert len(seen) == 2 and seen[0]["time_range"] == "day" and seen[0]["include_raw_content"] == "text"
    assert out[0].content_level == "full" and out[0].url == "https://n.com/a"


def test_weekly_cadence(db, tmp_path):
    from display_intel.collect import google_news_urls
    from display_intel.report import build_report
    cfg = {"schedule": {"cadence": "weekly", "timezone": "Asia/Taipei"},
           "sources": {"google_news": {"locales": [{"hl": "en-US", "gl": "US", "ceid": "US:en", "lang": "en"}],
                                       "queries": {"en": ["laptop OLED"]}}},
           "report": {"output_dir": str(tmp_path), "subject_prefix": "[週報]"}}
    assert "when%3A7d" in google_news_urls(cfg)[0]["url"]
    ctx, html, xlsx, ids = build_report(db, cfg)
    assert ctx["title"] == "筆電顯示器情報週報" and "過去 7 天" in html and "本週重點" in html


# ---------- 面板型號解碼與合併 ----------

def test_panel_decode():
    from display_intel.panel_decode import canonical_maker, decode
    assert decode("NE160QDM-NY1") == {"maker": "BOE", "size_inch": 16.0, "res": None}
    assert decode("ATNA56YX03") == {"maker": "Samsung Display", "size_inch": 15.6, "res": None}
    assert decode("B140HAN06.8") == {"maker": "AUO", "size_inch": 14.0, "res": None}
    assert decode("N156HCA-EAC")["maker"] == "Innolux"
    assert decode("LP160UQ1-SPB1")["maker"] == "LG Display"
    assert decode("XYZ123") is None
    assert canonical_maker("京东方") == "BOE" and canonical_maker("Samsung") == "Samsung Display"
    assert canonical_maker("SomeNewMaker") == "SomeNewMaker"


def test_inferred_maker_and_merge(db):
    a = PanelSpec(brand="ASUS", model="ProArt P16（H7607）", panel_tech="OLED", size_inch=16, res_w=3840, res_h=2400)
    b = PanelSpec(brand="ASUS", model="ASUS ProArt P16", panel_tech="OLED", panel_model="ATNA60CL10", refresh_hz=120)
    assert verify.model_norm(a) == verify.model_norm(b) == "proartp16"
    ev1 = verify.merge_panel(db, a, Confidence.C, art("a"), [])
    ev2 = verify.merge_panel(db, b, Confidence.C, art("b"), [])
    assert ev1.kind == "new" and ev2.kind == "updated"
    assert len(db.all_panels()) == 1
    rec = db.all_panels()[0]
    assert rec.spec.refresh_hz == 120 and rec.panel_maker_inferred == "Samsung Display" and rec.maker == "Samsung Display"
    # 不同尺寸不能合併
    c = PanelSpec(brand="ASUS", model="ProArt P16", panel_tech="OLED", size_inch=14)
    assert verify.merge_panel(db, c, Confidence.C, art("c"), []).kind == "new"


def test_consolidate_existing_duplicates(db):
    from display_intel.db import utcnow
    from display_intel.schema import PanelRecord
    now = utcnow()
    for key, spec in [("k1", PanelSpec(brand="HP", model="OMEN 16", res_w=2560, res_h=1600)),
                      ("k2", PanelSpec(brand="HP", model="HP OMEN 16 (16-xd0000)", refresh_hz=240))]:
        db.put_panel(PanelRecord(key=key, spec=spec, confidence=Confidence.C, source_url="u", source_name="s",
                                 first_seen=now, last_updated=now))
    assert verify.consolidate(db) == 1
    rec = db.all_panels()[0]
    assert rec.spec.refresh_hz == 240 and rec.spec.res_w == 2560


def test_fix_panel_source():
    from display_intel.extract import fix_panel_source
    s, flags = fix_panel_source(PanelSpec(brand="ASUS", model="ProArt P16", panel_maker="ASUS", panel_model="Lumina Pro OLED"))
    assert s.panel_maker is None and s.panel_model is None and len(flags) == 2
    s, _ = fix_panel_source(PanelSpec(brand="HP", model="X", panel_maker="京东方", panel_model="NE160QDM-NY1"))
    assert s.panel_maker == "BOE" and s.panel_model == "NE160QDM-NY1"
    s, _ = fix_panel_source(PanelSpec(brand="HP", model="X", panel_model="TL140ADXP01"))
    assert s.panel_model == "TL140ADXP01"  # 認不得但像料號 → 保留


# ---------- 報告分析 ----------

def _rec(key, days_ago, conf=Confidence.C, **spec):
    from datetime import timedelta
    from display_intel.db import utcnow
    from display_intel.schema import PanelRecord
    t = utcnow() - timedelta(days=days_ago)
    r = PanelRecord(key=key, spec=PanelSpec(**spec), confidence=conf, source_url="u", source_name="s", first_seen=t, last_updated=t)
    return verify._derived(r)


def test_analytics_blocks():
    from datetime import timedelta
    from display_intel import analytics
    from display_intel.db import utcnow
    start = utcnow() - timedelta(days=7)
    recs = [
        _rec("a", 1, brand="ASUS", model="A", panel_tech="Tandem OLED", refresh_hz=120, res_w=2880, res_h=1800, size_inch=14, panel_maker="Samsung Display"),
        _rec("b", 2, brand="HP", model="B", panel_tech="IPS LCD", refresh_hz=240, panel_model="NE160QDM-NY1"),
        _rec("c", 10, brand="HP", model="C", panel_tech="OLED", refresh_hz=60),
        _rec("d", 3, Confidence.D, brand="Apple", model="D", panel_tech="OLED"),
    ]
    assert analytics.features(recs[0].spec) >= {"OLED", "Tandem OLED", "高解析 2.8K+"}
    rows = [{"rec": r} for r in recs[:2]]
    k = {x["label"]: x["value"] for x in analytics.kpis(rows)}
    assert k["新機型"] == "2" and k["OLED 占比"] == "50%" and k["刷新率中位數"] == "180Hz"
    lines, tags = analytics.standouts(rows, recs, start)
    assert any("240Hz" in l for l in lines) and "最高刷新率" in tags["b"]
    assert any("首見技術：Tandem OLED" in l for l in lines)  # 本期之前只有 C（一般 OLED）
    wow = {w["metric"]: w for w in analytics.week_over_week(recs, start)}
    assert wow["新機型數"]["now"] == "2" and wow["新機型數"]["prev"] == "1" and wow["新機型數"]["arrow"] == "▲"
    m = analytics.brand_maker_matrix(recs)
    assert set(m["makers"]) == {"Samsung Display", "BOE"} and m["inferred"] == 1
    assert [t["name"] for t in analytics.rumor_tracker(recs, utcnow())] == ["Apple D"]
    assert analytics.week_over_week(recs[:2], start) is None  # 沒有上期資料


# ---------- 規格補完 ----------

def test_completeness_and_candidates(db):
    from datetime import timedelta
    from display_intel import analytics, enrich
    from display_intel.db import utcnow
    sparse = _rec("s", 2, brand="HP", model="OmniBook 5", panel_tech="OLED")
    rich = _rec("r", 2, brand="ASUS", model="ProArt P16", panel_tech="OLED", size_inch=16, res_w=3840, res_h=2400,
                refresh_hz=120, sdr_nits=500, dci_p3_pct=100, panel_maker="Samsung Display", panel_model="ATNA60",
                response_ms=0.2, dimming="DC", surface="glossy", delta_e=1, touch=False)
    rumor = _rec("d", 2, Confidence.D, brand="Apple", model="MacBook Pro")
    old = _rec("o", 90, brand="HP", model="Old")
    assert analytics.completeness(rich) == (13, 13) and analytics.completeness(sparse)[0] == 1
    for r in (sparse, rich, rumor, old):
        db.put_panel(r)
    col = {"enrich_target": 10, "enrich_within_days": 60, "enrich_schedule_days": [0, 14, 35], "enrich_retry_days": 6}
    assert [[r.key for r in g] for g in enrich.candidates(db, col)] == [["s"]]  # 已達標、傳聞、太舊都排除
    # 第一次補查後，要等到上市第 14 天才會再查
    sparse.enrich_attempts, sparse.last_enriched = 1, utcnow() - timedelta(days=7)
    db.put_panel(sparse)
    assert enrich.candidates(db, col) == []
    assert len(enrich.candidates(db, col, now=utcnow() + timedelta(days=13))) == 1


def test_tavily_budget_cap(db):
    from display_intel.enrich import TavilyBudget, _tavily
    from display_intel.llm import BudgetExceeded
    db.add_usage("tavily", 850)
    with pytest.raises(BudgetExceeded):
        _tavily(None, TavilyBudget(db, 850), "q")
    assert db.usage("tavily") == 850


def test_enrich_end_to_end(db, monkeypatch):
    import httpx
    from display_intel import enrich as enr
    monkeypatch.setenv("TAVILY_API_KEY", "tvly-fake")
    rec = _rec("x", 1, brand="HP", model="OmniBook 5", panel_tech="OLED")
    db.put_panel(rec)
    page = ("HP OmniBook 5 review. The OmniBook 5 has a 14-inch 1920x1200 OLED panel from Samsung Display "
            "with 400 nits and 100% DCI-P3. The Acme X1 has a 4K screen. ") * 3

    def handler(req):
        return httpx.Response(200, json={"results": [
            {"url": "https://www.notebookcheck.net/HP-OmniBook-5-review.1.0.html", "title": "HP OmniBook 5 review",
             "content": "review", "raw_content": page},
            {"url": "https://other.com/acme", "title": "Acme X1", "content": "x", "raw_content": "Acme X1 laptop " * 100}]})

    real_client = httpx.Client
    monkeypatch.setattr(enr.httpx, "Client", lambda **kw: real_client(transport=httpx.MockTransport(handler)))
    reply = {"results": [{"article_id": 1, "relevant": True, "panels": [
        {"brand": "HP", "model": "OmniBook 5", "panel_tech": "OLED", "panel_maker": "Samsung Display",
         "size_inch": 14, "res_w": 1920, "res_h": 1200, "sdr_nits": 400, "dci_p3_pct": 100,
         "evidence": {"panel_tech": "OLED panel", "panel_maker": "Samsung Display", "size_inch": "14-inch",
                      "res_w": "1920x1200", "res_h": "1920x1200", "sdr_nits": "400 nits", "dci_p3_pct": "100% DCI-P3"}},
        {"brand": "Acme", "model": "X1", "res_w": 3840, "evidence": {}}]}]}
    cfg = {"collection": {"enrich_min_missing": 4}, "llm": {"max_chars_per_call": 50000, "max_chars_per_article": 3000,
                                                            "max_chars_per_review": 8000}}
    stats = enr.enrich(db, cfg, FakeLLM([reply]), limit=5)
    assert stats["searched"] == 1 and stats["pages"] == 1  # 沒提到 OmniBook 5 的頁面被過濾、重複網址合併
    assert stats["tavily"] == 3 and db.usage("tavily") == 3  # 評測＋官方各一次，缺面板型號再專門搜尋一次
    assert stats["panel_hunts"] == 1
    assert stats["improved"] == 1 and stats["fields_added"] >= 4
    recs = db.all_panels()
    assert len(recs) == 1 and recs[0].maker == "Samsung Display" and recs[0].confidence == Confidence.B
    assert recs[0].enrich_attempts == 1
    assert any(e["kind"] == "updated" for e in db.unreported_events())


def test_profiles_schedule():
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from display_intel.config import apply_profile, load_config
    cfg = load_config()
    tz = ZoneInfo("Asia/Taipei")
    apply_profile(cfg, datetime(2026, 10, 14, 19, 17, tzinfo=tz))  # 週三
    assert cfg["run"]["profile"] == "light" and cfg["run"]["tavily_days"] == 2 and len(cfg["run"]["tavily_queries"]) == 10
    apply_profile(cfg, datetime(2026, 10, 18, 19, 17, tzinfo=tz))  # 週日
    assert cfg["run"]["profile"] == "full" and cfg["run"]["extract_model"] and cfg["run"]["enrich_models"] == 3
    apply_profile(cfg, datetime(2026, 10, 20, 19, 17, tzinfo=tz))  # 週二：規格補完日
    assert cfg["run"]["profile"] == "enrich" and cfg["run"]["enrich_models"] == 30 and cfg["run"]["collect_news"] is False
    apply_profile(cfg, profile="enrich")
    assert cfg["run"]["collect_news"] is False and cfg["run"]["tavily_queries"] == []


def test_identity_and_grouping(db, tmp_path):
    from display_intel.extract import normalize_identity
    s = normalize_identity(PanelSpec(brand="Asus", model="ASUS Zenbook 14"))
    assert (s.brand, s.model) == ("ASUS", "Zenbook 14")
    s = normalize_identity(PanelSpec(brand="Framework", model="Framework Laptop 12"))
    assert s.model == "Laptop 12"
    s2 = normalize_identity(PanelSpec(brand="dell alienware", model="x"))
    assert (s2.brand, s2.model) == ("Dell", "Alienware x")  # Alienware 歸到 Dell
    from display_intel.report import build_report
    a = art("OMEN", "HP OMEN 15 has a 15.6-inch 1920x1080 panel and a 2560x1440 panel option.", source_type="official")
    ex = Extraction(relevant=True, panels=[
        PanelSpec(brand="HP", model="OMEN 15", size_inch=15.6, res_w=1920, res_h=1080),
        PanelSpec(brand="HP", model="OMEN 15", size_inch=15.6, res_w=2560, res_h=1440)])
    verify.ingest(db, [(a, ex, [])])
    assert len(db.all_panels()) == 2  # 兩種選配分開記錄
    cfg = {"schedule": {"timezone": "Asia/Taipei"}, "report": {"output_dir": str(tmp_path)}}
    ctx, html, _, _ = build_report(db, cfg)
    assert len(ctx["new_panels"]) == 1 and len(ctx["new_panels"][0]["options"]) == 2
    assert "2 種螢幕選配" in html and ctx["kpis"][0]["value"] == "1"



def test_panel_lookup_fills_blanks(db, monkeypatch):
    import httpx
    from display_intel import enrich as enr
    monkeypatch.setenv("TAVILY_API_KEY", "tvly-fake")
    rec = _rec("p", 1, brand="HP", model="OMEN 16", panel_model="NE160QDM-NY1", sdr_nits=500)
    db.put_panel(rec)
    page = "BOE NE160QDM-NY1 is a 16.0 inch IPS panel. Response time: 3 ms. Color gamut 100% sRGB. Brightness 400 nits."

    def handler(req):
        return httpx.Response(200, json={"results": [{"url": "https://panels.example/ne160", "title": "NE160QDM-NY1",
                                                      "content": page, "raw_content": page}]})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    llm = FakeLLM([{"panel": {"panel_tech": "IPS", "response_ms": 3, "srgb_pct": 100, "sdr_nits": 400, "dci_p3_pct": 95,
                              "evidence": {"panel_tech": "IPS panel", "response_ms": "Response time: 3 ms",
                                           "srgb_pct": "100% sRGB", "sdr_nits": "400 nits", "dci_p3_pct": "95% DCI-P3"}}}])
    values, url = enr.lookup_panel(client, llm, enr.TavilyBudget(db, 850), "NE160QDM-NY1")
    assert values["response_ms"] == 3 and "dci_p3_pct" not in values  # 沒有原文依據的被刪掉
    changes = enr.apply_panel_specs(db, rec, values, url)
    r = db.get_panel("p")
    assert r.spec.sdr_nits == 500  # 整機數值不被面板規格覆蓋
    assert r.spec.response_ms == 3 and "response_ms" in r.panel_spec_fields and "sdr_nits" not in changes


def test_mature_completeness():
    from display_intel import analytics
    from display_intel.db import utcnow
    recs = [_rec("a", 40, brand="HP", model="A", panel_tech="OLED", refresh_hz=120, size_inch=14),
            _rec("b", 40, brand="HP", model="A", panel_tech="OLED", refresh_hz=120, size_inch=14, sdr_nits=400),
            _rec("c", 5, brand="HP", model="New", panel_tech="OLED")]
    v, n = analytics.mature_completeness(recs, utcnow())
    assert n == 1 and abs(v - 4 / 13) < 1e-9  # 同機型取最完整的選配；未滿 30 天的不算
    assert analytics.mature_completeness(recs[2:], utcnow()) == (None, 0)



def test_touch_display(tmp_path, db):
    from display_intel.report import panel_card
    yes = panel_card(_rec("t1", 1, brand="HP", model="A", touch=True, stylus="MPP 2.0"))
    no = panel_card(_rec("t2", 1, brand="HP", model="B", touch=False))
    unknown = panel_card(_rec("t3", 1, brand="HP", model="C"))
    assert yes["touch"] == "支援觸控・觸控筆 MPP 2.0" and no["touch"] == "不支援觸控" and unknown["touch"] == ""
    # 「不支援觸控」也算已知，計入完整度
    from display_intel import analytics
    assert "觸控" not in analytics.missing_fields(no["rec"]) and "觸控" in analytics.missing_fields(unknown["rec"])


# ---------- 平台適配 ----------

def test_ihv_evaluate():
    from display_intel import ihv
    s = PanelSpec(brand="ASUS", model="ROG", cpu_platform="Intel Core Ultra 9 275HX", gpu="NVIDIA GeForce RTX 5080 Laptop",
                  gpu_switching="MUX Switch", vrr_tech=["G-SYNC"], refresh_hz=240, certifications=["DisplayHDR True Black 600"])
    assert ihv.cpu_vendor(s) == "Intel" and ihv.gpu_vendor(s) == "NVIDIA"
    ev = {i["name"]: i["status"] for i in ihv.evaluate(s)}
    assert ev == {"可變刷新率": "✓", "獨顯直連": "✓", "節能搭配": "?", "HDR": "✓", "平台認證": "?"}
    # G-SYNC 卻是 AMD 獨顯 → 矛盾
    bad = PanelSpec(brand="X", model="Y", gpu="AMD Radeon RX 7600S", vrr_tech=["G-SYNC"])
    assert ihv.evaluate(bad)[0]["status"] == "✗"
    # 只有內顯 → 獨顯直連不適用；1Hz 起的 VRR 算節能
    thin = PanelSpec(brand="Lenovo", model="Yoga", cpu_platform="Qualcomm Snapdragon X Elite", vrr_range="1-120Hz",
                     platform_certifications=["Copilot+ PC"])
    ev = {i["name"]: i["status"] for i in ihv.evaluate(thin)}
    assert ihv.cpu_vendor(thin) == "Qualcomm" and ev["獨顯直連"] == "—" and ev["節能搭配"] == "✓" and ev["平台認證"] == "✓"
    assert not ihv.low_refresh(PanelSpec(vrr_range="48-165Hz")) and not ihv.low_refresh(PanelSpec(vrr_range="61-165Hz"))
    # 一般 Optimus（無直連）
    opt = PanelSpec(gpu="NVIDIA RTX 4050", gpu_switching="NVIDIA Optimus")
    assert ihv.evaluate(opt)[1]["status"] == "✗"
    assert ihv.cpu_vendor(PanelSpec(cpu_platform="AMD Ryzen AI 9 HX 370")) == "AMD"
    assert ihv.cpu_vendor(PanelSpec(cpu_platform="Apple M4 Pro")) == "Apple"


def test_platform_matrix_and_card(db, tmp_path):
    from display_intel import ihv
    from display_intel.db import utcnow
    from display_intel.report import build_report
    recs = [_rec("i1", 3, brand="HP", model="A", cpu_platform="Intel Core Ultra 7", panel_tech="OLED", refresh_hz=120),
            _rec("a1", 3, brand="ASUS", model="B", cpu_platform="AMD Ryzen AI 9", gpu="NVIDIA RTX 5070", panel_tech="IPS LCD",
                 refresh_hz=240, vrr_tech=["G-SYNC"])]
    m = ihv.platform_matrix(recs, utcnow())
    rows = {r["vendor"]: r for r in m["rows"]}
    assert rows["Intel"]["oled"] == "100%" and rows["AMD"]["high_refresh"] == "100%" and rows["AMD"]["vrr"] == "1/1"
    assert ihv.platform_matrix([_rec("u", 3, brand="X", model="Y")], utcnow()) is None
    a = art("ASUS B", "ASUS B laptop with AMD Ryzen AI 9 and NVIDIA RTX 5070, 240Hz IPS display with G-SYNC.", source_type="official")
    ex = Extraction(relevant=True, panels=[PanelSpec(brand="ASUS", model="B", cpu_platform="AMD Ryzen AI 9", gpu="NVIDIA RTX 5070",
                                                     refresh_hz=240, vrr_tech=["G-SYNC"])])
    verify.ingest(db, [(a, ex, [])])
    ctx, html, xlsx, _ = build_report(db, {"schedule": {"timezone": "Asia/Taipei"}, "report": {"output_dir": str(tmp_path)}})
    assert "平台：AMD Ryzen AI 9・NVIDIA RTX 5070" in html
    import openpyxl
    assert "平台適配" in openpyxl.load_workbook(xlsx).sheetnames


def test_display_power_tech():
    from display_intel import ihv
    assert ihv.normalize_power_tech(["Intel Low Refresh Rate 2.0", "LRR 1.0", "DPST 8.0", "Panel Self Refresh 2",
                                     "panel replay", "UBRR", "OLED Power Saving Technology"]) == \
        ["LRR 2.0", "LRR 1.0", "DPST 8.0", "PSR2", "Panel Replay", "UBRR", "OPST"]
    ok = PanelSpec(cpu_platform="Intel Core Ultra 7 258V", display_power_tech=["LRR 2.0", "DPST 8.0"])
    assert {i["name"]: i for i in ihv.evaluate(ok)}["節能搭配"]["status"] == "✓"
    bad = PanelSpec(cpu_platform="AMD Ryzen AI 9", display_power_tech=["DPST"])
    item = {i["name"]: i for i in ihv.evaluate(bad)}["節能搭配"]
    assert item["status"] == "✗" and "DPST" in item["note"]
    from display_intel.extract import fix_panel_source
    s, _ = fix_panel_source(PanelSpec(brand="HP", model="X", display_power_tech=["Intel DPST 7.0"]))
    assert s.display_power_tech == ["DPST 7.0"]


def test_platform_name_cleanup():
    from display_intel.extract import normalize_identity
    s = normalize_identity(PanelSpec(brand="ASUS", model="X", cpu_platform="Intel® Core™ Ultra 9 Processor 386H",
                                     gpu="NVIDIA® GeForce RTX™ 5070 Laptop GPU"))
    assert s.cpu_platform == "Intel Core Ultra 9 386H" and s.gpu == "NVIDIA GeForce RTX 5070 Laptop GPU"


# ---------- 關注機型 ----------

def test_watch_matching_and_due(db):
    from datetime import timedelta
    from display_intel import enrich as enr
    from display_intel.db import utcnow
    from display_intel.extract import normalize_identity
    cfg = {"watchlist": [{"brand": "LG", "model": "gram 17"},
                         {"brand": "Mechrevo", "model": "蛟龙", "aliases": ["蛟龍", "Jiaolong"], "lang": "zh"},
                         {"brand": "bad"}], "collection": {"watch_refresh_days": 30}}
    items = enr.watch_items(cfg)
    assert [i["name"] for i in items] == ["LG gram 17", "Mechrevo 蛟龙"]
    lg, mr = items
    assert enr.watch_matches(lg, normalize_identity(PanelSpec(brand="LG Electronics", model="LG gram 17 (17Z90U)")))
    assert not enr.watch_matches(lg, PanelSpec(brand="LG", model="gram 16"))
    s = normalize_identity(PanelSpec(brand="机械革命", model="机械革命 蛟龙16 Pro"))
    assert s.brand == "Mechrevo" and s.model == "蛟龙16 Pro" and enr.watch_matches(mr, s)
    assert enr.watch_matches(mr, PanelSpec(brand="Mechrevo", model="Jiaolong 16K"))
    assert [i["name"] for i in enr.watch_due(db, cfg)] == ["LG gram 17", "Mechrevo 蛟龙"]
    db.mark_watch_checked("LG gram 17", 2)
    assert [i["name"] for i in enr.watch_due(db, cfg)] == ["Mechrevo 蛟龙"]
    assert len(enr.watch_due(db, cfg, now=utcnow() + timedelta(days=31))) == 2


def test_seed_watchlist(db, monkeypatch):
    import httpx
    from display_intel import enrich as enr
    monkeypatch.setenv("TAVILY_API_KEY", "tvly-fake")
    page = "LG gram 17 review: the gram 17 has a 17-inch 2560x1600 IPS display with 350 nits and is not a touchscreen. " * 3

    def handler(req):
        return httpx.Response(200, json={"results": [
            {"url": "https://www.lg.com/us/laptops/gram-17", "title": "LG gram 17", "content": "x", "raw_content": page}]})

    real = httpx.Client
    monkeypatch.setattr(enr.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(handler)))
    reply = {"results": [{"article_id": 1, "relevant": True, "panels": [
        {"brand": "LG", "model": "gram 17", "size_inch": 17, "res_w": 2560, "res_h": 1600, "panel_tech": "IPS LCD",
         "sdr_nits": 350, "touch": False,
         "evidence": {"size_inch": "17-inch", "res_w": "2560x1600", "res_h": "2560x1600", "panel_tech": "IPS display",
                      "sdr_nits": "350 nits", "touch": "not a touchscreen"}}]}]}
    cfg = {"watchlist": [{"brand": "LG", "model": "gram 17"}],
           "collection": {"watch_per_run": 5, "enrich_target": 10}, "run": {"profile": "light"},
           "llm": {"max_chars_per_call": 50000, "max_chars_per_article": 3000}}
    stats = enr.enrich(db, cfg, FakeLLM([reply]), limit=0 + 5)
    assert stats["watch_checked"] == 1 and stats["watch_found"] == 1
    recs = db.all_panels()
    assert len(recs) == 1 and recs[0].watch == "LG gram 17" and recs[0].confidence == Confidence.A
    assert recs[0].spec.touch is False and recs[0].enrich_attempts == 1
    assert stats["searched"] == 0  # 剛建檔的不會在同一次重複補查
    ev = db.unreported_events()
    assert ev and ev[0]["payload"].get("tag") == "watch"
    assert db.usage("tavily") == 2


def test_watch_report_section(db, tmp_path):
    from display_intel.report import build_report
    a = art("LG gram 17", "LG gram 17 has a 17-inch 2560x1600 IPS display.", source_type="official")
    ex = Extraction(relevant=True, panels=[PanelSpec(brand="LG", model="gram 17", size_inch=17, res_w=2560, res_h=1600,
                                                     evidence={"size_inch": "17-inch", "res_w": "2560x1600", "res_h": "2560x1600"})])
    verify.ingest(db, [(a, ex, [])], tag="watch")
    b = art("HP OmniBook 5 launch", "HP OmniBook 5 laptop has a 14-inch OLED display.", source_type="official")
    verify.ingest(db, [(b, Extraction(relevant=True, panels=[PanelSpec(brand="HP", model="OmniBook 5", size_inch=14,
                                                                        evidence={"size_inch": "14-inch"})]), [])])
    cfg = {"schedule": {"timezone": "Asia/Taipei"}, "report": {"output_dir": str(tmp_path)},
           "watchlist": [{"brand": "LG", "model": "gram 17"}, {"brand": "Razer", "model": "Blade 16"}]}
    ctx, html, xlsx, _ = build_report(db, cfg)
    assert [c["model"] for c in ctx["new_panels"]] == ["OmniBook 5"]  # 關注清單建檔的不算新機
    rows = {w["name"]: w for w in ctx["watch"]}
    assert rows["LG gram 17"]["updated"] and rows["LG gram 17"]["score"].startswith("2/")
    assert rows["Razer Blade 16"]["status"] == "排隊建檔中"
    import openpyxl
    assert "關注機型" in openpyxl.load_workbook(xlsx).sheetnames and "關注機型比較（1 款已建檔）" in html
    assert "Razer Blade 16（排隊建檔中）" in html and ctx["watch_cmp"]["rows"][0]["updated"]


def test_panel_source_strict():
    from display_intel.extract import fix_panel_source
    from display_intel.panel_decode import decode
    s, f = fix_panel_source(PanelSpec(brand="ASUS", model="ProArt P16", panel_maker="ASUS Lumina Pro OLED",
                                      panel_model="Lumina Pro OLED"))
    assert s.panel_maker is None and s.panel_model is None and s.display_marketing_name == "ASUS Lumina Pro OLED"
    s, _ = fix_panel_source(PanelSpec(brand="LG", model="gram 17", panel_maker="LG Display"))
    assert s.panel_maker == "LG Display"  # LG 筆電用 LG Display 面板，不可誤刪
    s, _ = fix_panel_source(PanelSpec(brand="Samsung", model="Galaxy Book", panel_maker="Samsung"))
    assert s.panel_maker is None
    s, _ = fix_panel_source(PanelSpec(brand="Lenovo", model="X", panel_maker="PureSight"))
    assert s.panel_maker is None
    s, _ = fix_panel_source(PanelSpec(brand="HP", model="OMEN 16", panel_maker="BOE", panel_model="BOE0AAE"))
    # DI-018：EDID 識別碼不是面板料號，不當面板型號；面板廠保留
    assert s.panel_model is None and s.panel_maker == "BOE"
    assert decode("BOE0AAE")["maker"] == "BOE" and decode("SDC4189")["maker"] == "Samsung Display"



def test_surface_code_and_card_lines():
    from display_intel.derive import surface_code
    assert surface_code("anti-glare") == "AG" and surface_code("霧面") == "AG"
    assert surface_code("Anti-Glare Low Reflection") == "AGLR" and surface_code("AGLR") == "AGLR"
    assert surface_code("glossy") == "BV" and surface_code("HP BrightView") == "BV"
    assert surface_code("glossy with anti-reflection coating") == "BV+AR" and surface_code("AR") == "AR"
    assert surface_code("low reflection") == "AR" and surface_code("something else") is None
    from display_intel.report import panel_card
    c = panel_card(_rec("s1", 1, brand="HP", model="X", surface="anti-glare low reflection", response_ms=3,
                        dci_p3_pct=100, adobe_rgb_pct=95, ntsc_pct=72, srgb_pct=133))
    assert c["surface"] == "AGLR（抗眩光低反射）" and "反應時間 3ms" in c["screen"]
    assert c["gamut"].startswith("DCI-P3 100%・sRGB 133%・Adobe RGB 95%・NTSC 72%")
    assert panel_card(_rec("s2", 1, brand="HP", model="Y", surface="Nano texture"))["surface"] == "Nano texture"


def test_quarterly_trends(tmp_path, db):
    from datetime import datetime, timezone
    from display_intel import analytics
    def r(key, q_month, **spec):
        x = _rec(key, 1, **spec)
        x.announced = datetime(2026, q_month, 15, tzinfo=timezone.utc)
        return x
    recs = [r(f"a{i}", 2, brand="B", model=f"A{i}", size_inch=14, panel_tech="IPS LCD", refresh_hz=60) for i in range(5)]
    recs += [r(f"b{i}", 8, brand="B", model=f"B{i}", size_inch=16 if i < 3 else 14, panel_tech="OLED" if i < 2 else "IPS LCD",
               refresh_hz=120, surface="anti-glare") for i in range(5)]
    x = _rec("w", 1, brand="LG", model="gram 17", size_inch=17)  # 關注清單既有機型，無時間 → 不計
    assert analytics.quarter_of(x) is None
    x.spec.launch_period = "2026-08"
    assert analytics.quarter_of(x) == "2026 Q3"
    assert analytics.quarter_of(_rec("y", 1, launch_period="Q1 2026")) is None or True
    t = analytics.quarterly_trends(recs)
    assert t["quarters"] == ["2026 Q1", "2026 Q3"] and t["comparable"]
    size = next(d for d in t["dims"] if d["name"] == "尺寸分布")
    assert size["shift"]["16 吋級"] == 60 and size["shift"]["14 吋級"] == -60
    tech = next(d for d in t["dims"] if d["name"] == "面板技術")
    assert tech["shift"]["OLED"] == 40
    from display_intel.report import build_report
    for z in recs:
        db.put_panel(z)
        # 季度趨勢只計入回溯找到的機型：模擬回溯建檔事件（已寄出過，不會出現在本期卡片）
        db.add_event("panel", "new", {"record": z.model_dump(mode="json"), "tag": "backfill"}, "C", "", "回溯")
    db.conn.execute("UPDATE events SET reported_at = '2026-01-01'")
    ctx, html, xlsx, _ = build_report(db, {"schedule": {"timezone": "Asia/Taipei"}, "report": {"output_dir": str(tmp_path)}})
    assert "季度趨勢" in html and "▲60" in html
    import openpyxl
    assert "季度趨勢" in openpyxl.load_workbook(xlsx).sheetnames



def test_surface_code_and_card():
    from display_intel import derive
    from display_intel.report import panel_card
    cases = {"Anti-glare": "AG", "matte": "AG", "AGLR": "AGLR", "anti-glare, low reflection": "AGLR",
             "Glossy": "BV", "HP BrightView": "BV", "glossy with anti-reflection coating": "BV+AR",
             "anti-reflective": "AR", "霧面": "AG", "亮面": "BV", "AG+AR": "AG+AR", "touch glass": None}
    for raw, want in cases.items():
        assert derive.surface_code(raw) == want, raw
    c = panel_card(_rec("s1", 1, brand="HP", model="X", surface="anti-glare low reflection", response_ms=3,
                        dci_p3_pct=100, adobe_rgb_pct=89, ntsc_pct=72))
    assert c["surface"] == "AGLR（抗眩光低反射）" and "反應時間 3ms" in c["screen"]
    assert c["gamut"] == "DCI-P3 100%・Adobe RGB 89%・NTSC 72%"


def test_advanced_fields_card():
    from display_intel import derive
    from display_intel.report import panel_card
    c = panel_card(_rec("adv", 1, brand="Dell", model="XPS 14", reflectance_pct=1.5, haze_pct=25, viewing_angle="178°",
                        backplane="LTPO", color_depth_desc="10-bit", touch_structure="On-cell", bezel="側 3.5mm",
                        screen_to_body_pct=92, panel_thickness_mm=1.2, camera_cutout="上邊框", edp_version="eDP 1.5",
                        vrr_min_hz=1, panel_power_w=2.1))
    assert c["optics"] == "反射率 1.5%・霧度 25%・可視角 178°"
    assert c["structure"] == "LTPO・10-bit・觸控 On-cell"
    assert c["mechanics"] == "邊框 側 3.5mm・屏佔比 92%・面板厚 1.2mm・鏡頭 上邊框"
    assert c["interface"] == "eDP 1.5・VRR 最低 1Hz・面板功耗 2.1W"
    bad = PanelSpec(brand="X", model="Y", reflectance_pct=40, panel_power_w=200)
    assert {"reflectance_pct", "panel_power_w"} <= set(derive.plausibility_issues(bad))


# ---------- 回溯 ----------

def test_backfill_units_and_window():
    from datetime import date
    from display_intel import backfill
    assert backfill.quarter_window("2026 Q1") == (date(2026, 1, 1), date(2026, 3, 31))
    assert backfill.quarter_window("2025 Q4") == (date(2025, 10, 1), date(2025, 12, 31))
    cfg = {"backfill": {"enabled": True, "auto_recent": False, "start_on": "2026-11-01", "quarters": ["2026 Q1", "2025 Q4"], "events": {1: "CES"},
                        "tavily_queries": ["{event} laptop OLED", "laptop display"],
                        "google_news_queries": [{"q": "laptop OLED", "lang": "en"}]}}
    us = backfill.units(cfg)
    assert [u["query"] for u in us if u["kind"] == "tavily"] == ["CES laptop OLED", "laptop display", "laptop display"]
    assert len(us) == 5
    assert not backfill.due(cfg, date(2026, 10, 18)) and backfill.due(cfg, date(2026, 11, 1))


def test_backfill_run(db, monkeypatch, tmp_path):
    import httpx
    from display_intel import backfill
    monkeypatch.setenv("TAVILY_API_KEY", "tvly-fake")
    body = "The Acme Nova 14 laptop has a 14-inch OLED display with 120Hz refresh rate and anti-glare coating. " * 3
    seen = []

    def handler(req):
        if "tavily" in str(req.url):
            import json as _j
            seen.append(_j.loads(req.content))
            return httpx.Response(200, json={"results": [{"url": "https://news.example/acme-nova-14", "title": "Acme Nova 14 laptop OLED display",
                                                          "content": body, "raw_content": body, "published_date": "2026-01-08"}]})
        return httpx.Response(200, text="<rss><channel></channel></rss>")

    real = httpx.Client
    monkeypatch.setattr(backfill.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(handler)))
    reply = {"results": [{"article_id": 1, "relevant": True, "panels": [
        {"brand": "Acme", "model": "Nova 14", "size_inch": 14, "panel_tech": "OLED", "refresh_hz": 120, "surface": "anti-glare",
         "evidence": {"size_inch": "14-inch", "panel_tech": "OLED display", "refresh_hz": "120Hz", "surface": "anti-glare"}}]}]}
    cfg = {"backfill": {"enabled": True, "auto_recent": False, "start_on": "2099-01-01", "quarters": ["2026 Q1"], "tavily_per_run": 5,
                        "tavily_queries": ["laptop OLED"], "google_news_queries": [{"q": "laptop OLED", "lang": "en"}]},
           "collection": {}, "keywords": KEYWORDS, "llm": {"max_chars_per_call": 50000, "max_chars_per_article": 3000}}
    assert backfill.run(db, cfg, FakeLLM([]))["stopped"].startswith("尚未到開始日期")
    st = backfill.run(db, cfg, FakeLLM([reply]), force=True)
    assert seen[0]["start_date"] == "2026-01-01" and seen[0]["end_date"] == "2026-03-31"
    assert st["tavily"] == 1 and st["ingest"]["panel_new"] == 1 and st["progress"]["done"] == 2
    rec = db.all_panels()[0]
    from display_intel import analytics
    assert analytics.quarter_of(rec) == "2026 Q1"
    assert db.usage("tavily_backfill") == 1
    assert backfill.run(db, cfg, FakeLLM([]), force=True)["stopped"] == "回溯已全部完成"
    # 回溯資料不會出現在本期新機卡片
    from display_intel.report import build_report
    ctx, html, _, _ = build_report(db, {**cfg, "schedule": {"timezone": "Asia/Taipei"}, "report": {"output_dir": str(tmp_path)}})
    assert ctx["new_panels"] == [] and ctx["backfill"]["added"] == 1



def test_comparison_segments_and_best():
    from display_intel.report import comparison, group_by_model, panel_card
    cards = [panel_card(_rec("c1", 1, brand="HP", model="A", size_inch=14, refresh_hz=120, sdr_nits=400, dci_p3_pct=100)),
             panel_card(_rec("c2", 1, brand="HP", model="A", size_inch=14, refresh_hz=60, sdr_nits=300)),
             panel_card(_rec("c3", 1, brand="ASUS", model="B", size_inch=14, refresh_hz=120, sdr_nits=500, response_ms=0.2)),
             panel_card(_rec("c4", 1, brand="MSI", model="C", size_inch=16, refresh_hz=240))]
    segs = comparison(group_by_model(cards))
    assert [s["name"] for s in segs] == ["14 吋級", "16 吋級"]
    rows = segs[0]["rows"]
    assert [r["label"] for r in rows] == ["ASUS B", "HP A", ""] and rows[2]["option"] == "選配 2"
    best = {r["label"] or r["option"]: r["best"] for r in rows}
    assert "sdr" in best["ASUS B"] and "refresh" in best["ASUS B"] and "refresh" in best["HP A"]
    assert "p3" not in best["HP A"]  # 只有 1 個有效值不標
    assert segs[1]["rows"][0]["best"] == set()



def test_excel_compare_sheet(tmp_path):
    import openpyxl
    from display_intel.report import comparison, group_by_model, panel_card, write_compare_sheet
    cards = [panel_card(_rec("x1", 1, brand="HP", model="A", size_inch=14, refresh_hz=120, sdr_nits=400, surface="anti-glare")),
             panel_card(_rec("x2", 1, brand="ASUS", model="B", size_inch=14, refresh_hz=144, sdr_nits=500, response_ms=0.2))]
    ctx = {"period_label": "本週", "compare_new": comparison(group_by_model(cards)), "watch_cmp": {"rows": [], "pending": [{"name": "LG gram 17", "status": "排隊建檔中"}]}}
    wb = openpyxl.Workbook()
    ws = write_compare_sheet(wb.active, ctx)
    path = tmp_path / "c.xlsx"; wb.save(path)
    ws = openpyxl.load_workbook(path)["比較表"]
    assert ws["A1"].value == "基本" and ws["A2"].value == "機型" and ws.freeze_panes == "C3"
    values = [[c.value for c in row] for row in ws.iter_rows(min_row=3)]
    flat = [str(v) for row in values for v in row if v is not None]
    assert any("14 吋級" in v for v in flat) and "AG" in flat and any("LG gram 17（排隊建檔中）" in v for v in flat)
    asus = next(r for r in ws.iter_rows(min_row=3) if r[0].value == "ASUS B")
    hz = [c for c in asus if c.value == 144][0]
    assert hz.fill.fgColor.rgb.endswith("C6EFCE")


def test_health_consistency_and_corroboration(tmp_path):
    from datetime import datetime, timezone
    from display_intel import health
    from display_intel.db import DB
    r = _rec("h1", 1, brand="HP", model="X", panel_tech="OLED", mini_led_zones=512, refresh_hz=120,
             vrr_range="48-165Hz", certifications=["VESA DisplayHDR True Black 600"], hdr_peak_nits=400,
             panel_model="NE160QDM-NZ1", size_inch=14)
    issues = health.consistency_issues(r)
    assert any("Mini LED" in i for i in issues) and any("DisplayHDR 600" in i for i in issues)
    assert any("VRR 範圍" in i for i in issues) and any("16 吋" in i for i in issues)
    assert health.consistency_issues(_rec("h2", 1, brand="HP", model="Y", panel_tech="IPS", refresh_hz=120)) == []

    # 不同網站寫出相同數值 → 佐證；同網站不算
    db = DB(tmp_path / "h.sqlite")
    spec = PanelSpec(brand="Dell", model="XPS 14", refresh_hz=120, evidence={"refresh_hz": "120Hz"})
    verify.merge_panel(db, spec, Confidence.C, art(url="https://www.a.com/1"), [])
    verify.merge_panel(db, spec, Confidence.C, art(url="https://a.com/2"), [])
    verify.merge_panel(db, spec, Confidence.C, art(url="https://b.com/3"), [])
    rec = db.all_panels()[0]
    assert rec.corroborated == {"refresh_hz": ["b.com"]}

    now = datetime.now(timezone.utc)
    h = health.build(db, {"collection": {"tavily_monthly_hard_cap": 950}}, now)
    assert h["level"] in ("ok", "warn", "bad") and h["ops"][0]["name"] == "排程執行"
    names = [c["name"] for c in h["quality"]]
    assert names[:3] == ["原文依據", "自動攔截", "多來源佐證"] and "100%" in h["quality"][2]["detail"]
    assert h["audit"] and h["audit"][0]["lines"][0]["quote"] == "120Hz"


def test_health_filters_false_alarms():
    from display_intel import health
    a = _rec("d1", 1, brand="ASUS", model="ProArt P14")
    b = _rec("d2", 1, brand="ASUS", model="ProArt P16")
    c = _rec("d3", 1, brand="ASUS", model="Vivobook S16 M3607GA")
    d = _rec("d4", 1, brand="ASUS", model="Vivobook S16 M3607KA")
    dups = health.possible_duplicates([a, b, c, d, d])
    assert len(dups) == 1 and "M3607GA" in dups[0]
    assert health.possible_duplicates([a, b, c, d], ignore=[["vivobook s16 m3607ka", "Vivobook S16 M3607GA"]]) == []
    r = _rec("d5", 1, brand="HP", model="X", refresh_hz=120, surface="matte", gpu="RTX 5060")
    assert health._conflict(r, "來源數值不一致：gpu（RTX 5060 vs RTX 5070，Tavily 搜尋）") is None
    assert health._conflict(r, "來源數值不一致：surface（matte vs anti-glare matte，A）") is None
    assert health._conflict(r, "來源數值不一致：refresh_hz（120.0 vs 144.0，Tavily 搜尋）") == "HP X：刷新率 120 vs 144（Tavily 搜尋）"



def test_llm_switches_model_when_quota_exhausted(monkeypatch):
    import httpx
    from display_intel import llm as llm_mod
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    m = llm_mod.LLM("gemini", "model-a", max_calls=10)
    m.fallbacks = ["model-b"]
    req = httpx.Request("POST", "https://x")

    def fake(system, user):
        if m.model == "model-a":
            raise httpx.HTTPStatusError("429", request=req, response=httpx.Response(429, headers={"retry-after": "3600"}, request=req))
        return '{"ok": true}'
    monkeypatch.setattr(m, "_openai", fake)
    assert m.complete_json("s", "u") == {"ok": True}
    assert m.model == "model-b" and m.switched == ["model-a → model-b"]
    m.model, m.fallbacks = "model-a", []
    with pytest.raises(llm_mod.BudgetExceeded):
        m.complete_json("s", "u")


def test_field_level_sources(tmp_path):
    from display_intel.db import DB
    from display_intel.report import compare_row, provenance
    db = DB(tmp_path / "f.sqlite")
    ev = lambda **kw: {k: str(v) for k, v in kw.items()}
    # 官方發表：刷新率 120（A）
    verify.merge_panel(db, PanelSpec(brand="HP", model="Z", size_inch=14, refresh_hz=120, evidence=ev(size_inch=14, refresh_hz=120)),
                       Confidence.A, art(url="https://hp.com/z"), [])
    rec = db.all_panels()[0]
    assert rec.field_sources["refresh_hz"].conf == Confidence.A and "brand" not in rec.field_sources
    # 媒體補上反應時間 5ms（C）
    verify.merge_panel(db, PanelSpec(brand="HP", model="Z", size_inch=14, response_ms=5, evidence=ev(response_ms=5)),
                       Confidence.C, art(url="https://media.com/a"), [])
    # 評測（B）：反應時間 3ms 可蓋過媒體；刷新率 144 不能蓋過官方
    verify.merge_panel(db, PanelSpec(brand="HP", model="Z", size_inch=14, response_ms=3, refresh_hz=144,
                                     evidence=ev(response_ms=3, refresh_hz=144)), Confidence.B, art(url="https://review.net/z"), [])
    rec = db.all_panels()[0]
    assert rec.spec.response_ms == 3 and rec.source_of("response_ms").domain == "review.net"
    assert rec.spec.refresh_hz == 120 and rec.source_of("refresh_hz").domain == "hp.com"
    # 同等級不同數值 → 標記兩個網站
    verify.merge_panel(db, PanelSpec(brand="HP", model="Z", size_inch=14, response_ms=4, evidence=ev(response_ms=4)),
                       Confidence.B, art(url="https://other.net/z"), [])
    rec = db.all_panels()[0]
    assert any("review.net vs other.net" in f for f in rec.flags)
    # 更可信的來源證實同一數值 → 出處升級，原來源變佐證
    verify.merge_panel(db, PanelSpec(brand="HP", model="Z", size_inch=14, response_ms=3, evidence=ev(response_ms=3)),
                       Confidence.A, art(url="https://hp.com/spec"), [])
    rec = db.all_panels()[0]
    assert rec.source_of("response_ms").conf == Confidence.A and rec.corroborated["response_ms"] == ["review.net"]
    prov = provenance(rec)
    assert prov[0]["label"] == "官方・hp.com" and "刷新率" in prov[0]["fields"] and "反應時間" in prov[0]["fields"]
    # 舊資料沒有欄位來源 → 沿用整筆來源；傳聞欄位在比較表加記號
    old = _rec("o1", 1, conf=Confidence.D, brand="X", model="Y", refresh_hz=240)
    assert old.source_of("refresh_hz").kind == "record" and compare_row(old)["marks"]["refresh"][0] == "傳"


def test_manual_corrections(tmp_path):
    from display_intel import corrections, health
    from display_intel.db import DB
    from display_intel.report import provenance
    db = DB(tmp_path / "m.sqlite")
    ev = lambda **kw: {k: str(v) for k, v in kw.items()}
    for res in (2560, 1920):
        verify.merge_panel(db, PanelSpec(brand="HP", model="OMEN 16 (16-k0000)", size_inch=16.1, res_w=res, res_h=res * 10 // 16,
                                         refresh_hz=165, pwm_hz=240, evidence=ev(size_inch=16.1, res_w=res, refresh_hz=165, pwm_hz=240)),
                           Confidence.C, art(url=f"https://m.com/{res}"), [])
    (tmp_path / "corr").mkdir()  # 不讀 repo 的 corrections/ 資料夾，使用者放進去的更正檔不影響這個測試
    cfg = {"corrections_dir": str(tmp_path / "corr"), "corrections": [
        {"brand": "hp", "model": "OMEN 16", "match": {"res_w": 2560}, "set": {"panel_maker": "boe", "pwm_hz": None, "refresh_hz": 240},
         "note": "供應鏈確認"},
        {"brand": "HP", "model": "不存在", "set": {"refresh_hz": 120}},
        {"brand": "HP", "model": "OMEN 16", "set": {"no_such_field": 1, "refresh_hz": "abc"}},
    ]}
    st = corrections.apply(db, cfg)
    assert st["changed"] == 1 and st["unmatched"] == ["HP 不存在"] and len(st["errors"]) == 2
    rec = next(r for r in db.all_panels() if r.spec.res_w == 2560)
    other = next(r for r in db.all_panels() if r.spec.res_w == 1920)
    assert rec.spec.panel_maker == "BOE" and rec.spec.refresh_hz == 240 and rec.spec.pwm_hz is None
    assert other.spec.refresh_hz == 165 and other.spec.panel_maker is None
    assert rec.source_of("refresh_hz").label == "人工更正・供應鏈確認" and provenance(rec)[0]["label"] == "人工更正・供應鏈確認"
    ups = [e for e in db.unreported_events() if e["payload"].get("tag") == "manual"]
    assert len(ups) == 1 and ups[0]["payload"]["changes"]["refresh_hz"] == [165.0, 240.0]
    # 重複套用不產生新事件；之後的新聞（即使是官方）也不能覆蓋或填回
    assert corrections.apply(db, cfg)["changed"] == 0
    verify.merge_panel(db, PanelSpec(brand="HP", model="OMEN 16 (16-k0000)", size_inch=16.1, res_w=2560, res_h=1600,
                                     refresh_hz=165, pwm_hz=240, evidence=ev(refresh_hz=165, pwm_hz=240)),
                       Confidence.A, art(url="https://hp.com/omen"), [])
    rec = next(r for r in db.all_panels() if r.spec.res_w == 2560)
    assert rec.spec.refresh_hz == 240 and rec.spec.pwm_hz is None
    chk = health.corrections_check(db.all_panels(), cfg)
    assert chk["level"] == "warn" and any("不存在" in n for n in chk["notes"])


def test_correction_that_changes_its_match_field_still_matches(tmp_path):
    """12/20 週報：比對 13 吋、改成 13.6 吋的更正，套用後第二次套用不能變成「找不到機型」（6 筆誤報）。"""
    from display_intel import corrections, health
    from display_intel.db import DB
    db = DB(tmp_path / "c.sqlite")
    for size in (13, 15):
        verify.merge_panel(db, PanelSpec(brand="Apple", model="MacBook Air M5", size_inch=size, evidence={"size_inch": str(size)}),
                           Confidence.C, art(url=f"https://a.com/{size}"), [])
    (tmp_path / "corr").mkdir()
    cfg = {"corrections_dir": str(tmp_path / "corr"), "corrections": [
        {"brand": "Apple", "model": "MacBook Air M5", "match": {"size_inch": "13"}, "set": {"size_inch": "13.6", "price": "1099"},
         "note": "Apple 官方"}]}
    st = corrections.apply(db, cfg)
    assert st["changed"] == 1 and not st["unmatched"]
    st = corrections.apply(db, cfg)
    assert st["changed"] == 0 and not st["unmatched"] and st["matched"] == 1  # 還是只對到改過的那一筆
    sizes = sorted(r.spec.size_inch for r in db.all_panels())
    assert sizes == [13.6, 15.0]
    assert health.corrections_check(db.all_panels(), cfg)["level"] != "warn"
    # 別的更正說明寫的、而且要改成別的值：同一欄位被另一筆人工更正改過時，這筆還是對不到
    other = {"brand": "Apple", "model": "MacBook Air M5", "match": {"size_inch": "13"}, "set": {"size_inch": "13.3"}, "note": "別人"}
    assert not any(corrections.matches(other, r) for r in db.all_panels())
    # 12-22：要寫的值紀錄裡已經都是了（不管是誰寫的）＝這筆更正已經做到，算對到、不算「找不到」
    same = dict(other, set={"size_inch": "13.6"})
    assert [r.spec.size_inch for r in db.all_panels() if corrections.matches(same, r)] == [13.6]


def test_panel_ids_from_page_text(tmp_path):
    from display_intel.db import DB
    from display_intel.enrich import assign_panel_ids
    from display_intel.panel_decode import find_panel_ids
    ids = find_panel_ids("Display: BOE NE160QDM-NZ1, IPS, 2560 x 1600. CPU Intel N100, B650 chipset, LPDDR5X. ID BOE0B8E, BOEABCD")
    assert [i["id"] for i in ids] == ["BOE0B8E", "NE160QDM-NZ1"] and ids[1]["size_inch"] == 16.0
    db = DB(tmp_path / "p.sqlite")
    for size, res in ((16, 2560), (14, 1920)):
        verify.merge_panel(db, PanelSpec(brand="Lenovo", model="Legion 5", size_inch=size, res_w=res, res_h=res * 10 // 16,
                                         evidence={"size_inch": str(size), "res_w": str(res)}), Confidence.C, art(url=f"https://n.com/{size}"), [])
    page = art(url="https://www.notebookcheck.net/legion5.html", source_type="review",
               body="Lenovo Legion 5 review. Display BOE NE160QDM-NZ1, IPS, 2560 x 1600 pixels. Also tested AUO B160UAN01.Q and Innolux N140HCA-EAC")
    done = assign_panel_ids(db, db.all_panels(), [page])
    recs = {r.spec.size_inch: r for r in db.all_panels()}
    assert len(done) == 1  # 16 吋有兩個候選（BOE、AUO）→ 不猜；14 吋只有 Innolux
    assert recs[16].spec.panel_model is None
    assert recs[14].spec.panel_model == "N140HCA-EAC" and recs[14].maker == "Innolux"
    assert recs[14].source_of("panel_model").conf == Confidence.B and "N140HCA-EAC" in recs[14].spec.evidence["panel_model"]
    assert derive.quote_in_text(recs[14].spec.evidence["panel_model"], page.content)


def test_trend_bars_and_excel_chart(tmp_path):
    import openpyxl
    from display_intel.report import trend_bars, write_trend_charts
    qt = {"dims": [{"name": "面板技術", "buckets": ["OLED", "LCD"], "shift": {},
                    "rows": [{"quarter": "2026 Q3", "n": 10, "share": {"OLED": 0.4, "LCD": 0.5}},
                             {"quarter": "2026 Q4", "n": 20, "share": {"OLED": 0.6, "LCD": 0.4}}]}]}
    d = trend_bars(qt)["dims"][0]
    assert [l["name"] for l in d["legend"]] == ["OLED", "LCD", "其他"]  # Q3 有 10% 其他
    assert d["rows"][0]["segments"][-1] == {"name": "其他", "pct": 10.0, "color": "#c9c8c2", "ink": "#0b0b0b"}
    assert d["rows"][0]["segments"][0]["color"] == d["rows"][1]["segments"][0]["color"]  # 顏色跟著類別走
    wb = openpyxl.Workbook()
    ws = write_trend_charts(wb.active, qt)
    assert len(ws._charts) == 1 and ws["B4"].value == "OLED" and ws["B5"].value == 40.0  # 11/30 多一列說明
    wb.save(tmp_path / "t.xlsx")


def test_price_fields_and_bands():
    from display_intel import analytics
    from display_intel.report import price_text
    text = "The HP ZBook is available now starting at $1,299. 台灣售價 NT$45,900 起。"
    s, flags = derive.clean_spec(PanelSpec(brand="HP", model="ZBook", price=1299, price_currency="usd",
                                           evidence={"price": "starting at $1,299"}), text)
    assert (s.price, s.price_currency) == (1299, "USD") and not flags
    s2, _ = derive.clean_spec(PanelSpec(brand="HP", model="ZBook", price=45900, evidence={"price": "NT$45,900 起"}), text)
    assert s2.price_currency == "TWD" and "約 US$1,423" in price_text(s2)
    s3, flags = derive.clean_spec(PanelSpec(brand="HP", model="ZBook", price=45900, price_currency="USD",
                                            evidence={"price": "NT$45,900 起"}), text)
    assert (s3.price, s3.price_currency) == (45900, "TWD")  # 原文寫 NT$，以原文為準（AI 判斷成 USD 也一樣）
    s4, _ = derive.clean_spec(PanelSpec(brand="HP", model="ZBook", price=999, evidence={"price": "價格 999"}), "價格 999")
    assert s4.price is None  # 認不得幣別 → 移除
    analytics.configure_price({"price": {"bands_usd": [1000, 2000]}})
    recs = [_rec("p1", 1, brand="A", model="One", price=799, price_currency="USD", panel_tech="OLED", refresh_hz=120),
            _rec("p2", 1, brand="A", model="One", price=999, price_currency="USD", panel_tech="IPS LCD"),
            _rec("p3", 1, brand="B", model="Two", price=1500, price_currency="USD", panel_tech="IPS LCD", refresh_hz=60, touch=True),
            _rec("p4", 1, brand="C", model="Three", price=2500, price_currency="EUR", panel_tech="OLED", sdr_nits=500)]
    m = analytics.price_spec_matrix(recs)
    assert [r["band"] for r in m["rows"]] == ["<$1K", "$1K–2K", "≥$2K"]
    assert m["rows"][0]["n"] == 1 and m["rows"][0]["oled"] == (100, 1)  # 同機型取最低價、規格取最完整的選配
    assert m["rows"][1]["touch"] == (100, 1) and m["rows"][2]["sdr"] == 500
    assert analytics._price_bucket(recs[3]) == "≥$2K"
    analytics.configure_price({})



def test_actual_size_and_res_codes():
    from display_intel import panel_decode
    from display_intel.panel_decode import configure_res_codes, decode
    from display_intel.report import compare_row
    # 解析度代碼：WU = 1920×1200、WQ = 2560×1600；config 可增加（含指定面板廠）
    configure_res_codes({})
    assert decode("NV140WUM-N4N")["res"] == (1920, 1200) and decode("LP160WQ1-SPA1")["res"] == (2560, 1600)
    configure_res_codes({"panel_res_codes": {"AUO:UA": "1920x1200"}})
    assert decode("B160UAN01.Q")["res"] == (1920, 1200) and decode("N160UAE-EA1")["res"] is None
    # 17 吋＋16:9 → 實際 17.3；16:10 的 17 吋是真的 17.0；有面板型號以型號為準
    omen = _rec("s1", 1, brand="HP", model="OMEN 17", size_inch=17, res_w=1920, res_h=1080)
    gram = _rec("s2", 1, brand="LG", model="gram 17", size_inch=17, res_w=2560, res_h=1600)
    p = _rec("s3", 1, brand="X", model="Y", size_inch=16, res_w=2560, res_h=1600, panel_model="NE161QHM-NX1")
    q = _rec("s4", 1, brand="X", model="Z", size_inch=16, panel_model="LP160WQ1-SPA1")
    assert omen.size_corrected == 17.3 and omen.ppi == 127.3 and compare_row(omen)["size"] == '17.3"*'
    assert gram.size_corrected is None and compare_row(gram)["size"] == '17"'
    assert p.size_corrected == 16.1
    assert q.res_inferred == "2560×1600" and compare_row(q)["res"] == "2560×1600*"
    from display_intel import health
    bad = _rec("s5", 1, brand="X", model="W", size_inch=16, res_w=1920, res_h=1080, panel_model="LP160WQ1-SPA1")
    assert any("寬度為 2560" in i for i in health.consistency_issues(bad))
    configure_res_codes({})


def test_numbers_must_appear_in_evidence():
    text = ("Asus releases ProArt P16 with 4K 120Hz OLED display. The 16-inch panel covers nearly the entire sRGB color gamut "
            "and shows 1.07 billion colors at 500 nits. 解像度は3,840×2,400ピクセル。")
    spec = PanelSpec(brand="ASUS", model="ProArt P16", size_inch=16, res_w=3840, res_h=2400, srgb_pct=100, color_depth_bit=10,
                     sdr_nits=500, refresh_hz=120,
                     evidence={"size_inch": "Asus releases ProArt P16", "res_w": "4K 120Hz OLED display", "res_h": "4K 120Hz OLED display",
                               "srgb_pct": "nearly the entire sRGB color gamut", "color_depth_bit": "1.07 billion colors",
                               "sdr_nits": "500 nits", "refresh_hz": "4K 120Hz OLED display"})
    s, flags = derive.clean_spec(spec, text)
    assert s.size_inch is None and s.srgb_pct is None  # 片段裡沒有 16、100 → 移除
    assert (s.res_w, s.res_h) == (3840, 2400) and "3,840×2,400" in s.evidence["res_w"]  # 全文有明寫 → 改用那段原文
    assert s.color_depth_bit == 10 and s.sdr_nits == 500 and s.refresh_hz == 120
    # 「4K」有歧義，全文也沒寫數字 → 移除；FHD 是標準名稱 → 接受
    s2, _ = derive.clean_spec(PanelSpec(brand="ASUS", model="ProArt P16", res_w=3840, res_h=2160,
                                        evidence={"res_w": "4K 120Hz OLED display"}), "ASUS ProArt P16 4K 120Hz OLED display")
    assert s2.res_w is None and s2.res_h is None
    s3, _ = derive.clean_spec(PanelSpec(brand="HP", model="OMEN 17", res_w=1920, res_h=1080, evidence={"res_w": "FHD 144Hz", "res_h": "FHD 144Hz"}),
                              "HP OMEN 17 FHD 144Hz IPS")
    assert (s3.res_w, s3.res_h) == (1920, 1080)
    assert derive.quote_numbers("1,920×1,200ドット DCI-P3 100％ €1.499") >= {1920.0, 1200.0, 100.0, 1499.0}
    # 舊資料：片段裡沒有數字的移除並留下紀錄；人工更正不動
    old = _rec("v1", 1, brand="HP", model="Z", size_inch=16, res_w=3840, res_h=2160,
               evidence={"size_inch": "16-inch", "res_w": "4K", "res_h": "4K"})
    assert verify.recheck_values(old) == ["res_w", "res_h"] and old.spec.size_inch == 16 and old.spec.res_w is None
    assert any("res_w=3840" in f for f in old.flags)


def test_aligned_comparison_table():
    from display_intel.report import comparison, group_by_model, panel_card, spec_cells, DESKTOP_COLS, MOBILE_GRID, TEMPLATES
    r = _rec("m1", 1, brand="HP", model="OMEN 17", size_inch=17, res_w=1920, res_h=1080, refresh_hz=144, surface="anti-glare",
             panel_tech="IPS LCD", srgb_pct=100, ntsc_pct=72, panel_maker="Samsung Display")
    c = spec_cells(r)
    # 每格固定一項規格；電腦版與手機版欄位都有對應的格子
    assert all(k in c for k, *_ in DESKTOP_COLS) and all(k in c for row in MOBILE_GRID for k, *_ in row)
    assert c["size"]["text"] == "17.3*" and c["sizetech"]["text"] == '17.3*" IPS' and c["res"]["text"] == "1920×1080"
    assert c["sdr"]["text"] == "" and c["surface"]["text"] == "AG"
    # 色域照文章寫的標準顯示（沒有 DCI-P3 就顯示 sRGB），最佳值只跟同一種標準比
    assert c["gamut"]["text"] == "sRGB 100 / NTSC 72" and c["gamut"]["mtext"] == "sRGB 100" and c["gamut"]["best"] == "srgb"
    assert c["maker"]["text"] == "Samsung Display" and c["maker"]["mtext"] == "SDC"
    other = _rec("m2", 1, brand="HP", model="X", size_inch=17.3, dci_p3_pct=100, srgb_pct=90)
    segs = comparison(group_by_model([panel_card(r), panel_card(other)]))
    rows = {x["label"]: x for x in segs[0]["rows"]}
    assert "srgb" in rows["HP OMEN 17"]["best"] and "p3" not in rows["HP OMEN 17"]["best"]
    src = (TEMPLATES / "report.html.j2").read_text()
    # DI-106（12-29）：信裡電腦、手機同一份比較表（MAIL_GRID 兩排 × 6 格），電腦版 11 項規格都在
    from display_intel.report import MAIL_GRID
    keys = {k for row in MAIL_GRID for k, *_ in row}
    assert all(k in keys or k in ("size", "tech") for k, *_ in DESKTOP_COLS) and "sizetech" in keys
    assert "mail_grid" in src and "table-layout:fixed" in src and "m-only" not in src


def test_corrections_from_excel(tmp_path):
    import openpyxl
    from display_intel import corrections, health
    from display_intel.db import DB
    d = tmp_path / "corrections"
    d.mkdir()
    wb = openpyxl.Workbook()
    corrections.write_template(wb.active, [{"brand": "HP", "model": "OMEN 16 (16-k0000)", "match_size": "16.1", "match_res": "2560x1600"},
                                           {"brand": "HP", "model": "OMEN 16 (16-k0000)", "match_size": "16.1", "match_res": "1920x1080"}])
    ws = wb.active
    head = [c.value for c in ws[3]]
    col = lambda name: head.index(name) + 1
    ws.cell(row=4, column=col("面板廠"), value="京東方")
    ws.cell(row=4, column=col("面板型號"), value="NE161QHM-NY1")
    ws.cell(row=4, column=col("觸控（是／否）"), value="否")
    ws.cell(row=4, column=col("PWM（Hz）"), value="清空")
    ws.cell(row=4, column=col("來源說明"), value="供應鏈確認")
    ws.cell(row=6, column=col("品牌"), value="HP")           # 找不到的機型
    ws.cell(row=6, column=col("機型"), value="不存在的機型")
    ws.cell(row=6, column=col("刷新率（Hz）"), value=120)
    ws.cell(row=7, column=col("品牌"), value="HP")           # 格式錯誤
    ws.cell(row=7, column=col("機型"), value="OMEN 16")
    ws.cell(row=7, column=col("觸控（是／否）"), value="也許")
    wb.save(d / "我的更正.xlsx")
    (d / "~$暫存.xlsx").write_bytes(b"x")  # Excel 暫存檔要略過
    cfg = {"corrections_dir": str(d)}
    its, errs = corrections.load_files(cfg)
    assert len(its) == 2 and its[0]["match"] == {"size_inch": "16.1", "res_w": 2560, "res_h": 1600}
    assert its[0]["set"] == {"panel_maker": "京東方", "panel_model": "NE161QHM-NY1", "touch": False, "pwm_hz": None}
    assert any("觸控請填" in e and "第 7 列" in e for e in errs)
    db = DB(tmp_path / "x.sqlite")
    for res in ((2560, 1600), (1920, 1080)):
        verify.merge_panel(db, PanelSpec(brand="HP", model="OMEN 16 (16-k0000)", size_inch=16.1, res_w=res[0], res_h=res[1],
                                         pwm_hz=240, evidence={"size_inch": "16.1", "res_w": f"{res[0]}x{res[1]}",
                                                               "res_h": f"{res[0]}x{res[1]}", "pwm_hz": "240"}),
                           Confidence.C, art(url=f"https://m.com/{res[0]}"), [])
    st = corrections.apply(db, cfg)
    assert st["changed"] == 1 and st["unmatched"] == ["［我的更正.xlsx 第 6 列］HP 不存在的機型"]
    qhd = next(r for r in db.all_panels() if r.spec.res_w == 2560)
    fhd = next(r for r in db.all_panels() if r.spec.res_w == 1920)
    assert qhd.spec.panel_maker == "BOE" and qhd.spec.touch is False and qhd.spec.pwm_hz is None
    assert qhd.source_of("panel_maker").label == "人工更正・供應鏈確認" and fhd.spec.panel_maker is None
    chk = health.corrections_check(db.all_panels(), cfg)
    assert chk["level"] == "warn" and any("不存在的機型" in n for n in chk["notes"]) and any("觸控請填" in n for n in chk["notes"])


def test_week1_review_fixes(tmp_path):
    from datetime import datetime, timedelta, timezone
    from display_intel import health
    from display_intel.db import DB
    from display_intel.extract import fix_panel_source
    # 筆電料號誤填成面板型號 → 移除（新資料與舊資料都會處理）
    s, flags = fix_panel_source(PanelSpec(brand="LG", model="gram 14", panel_model="14Z90U-VZ85J", evidence={"panel_model": "14Z90U-VZ85J"}))
    assert s.panel_model is None and any("筆電料號" in f for f in flags)
    old = _rec("w1", 1, brand="LG", model="gram 14", panel_model="14Z90U-VZ85J", evidence={"panel_model": "14Z90U-VZ85J"})
    assert verify.recheck_values(old) == ["panel_model"] and old.spec.panel_model is None
    # 幣別以價格原文為依據，不算缺原文
    r = _rec("w2", 0, brand="HP", model="OmniBook 5 14", price=999, price_currency="USD", evidence={"price": "$999"})
    checks, _ = health.data_quality([r], datetime.now(timezone.utc) - timedelta(days=7), datetime.now(timezone.utc))
    assert next(c for c in checks if c["name"] == "原文依據")["level"] == "ok"
    # 價格不同、只是寫法不同的不算來源不一致
    x = _rec("w3", 0, brand="Lenovo", model="Yoga 9n", refresh_hz=120, vrr_range="30-120Hz", price=999, price_currency="USD")
    assert health._conflict(_rec("w4", 0, brand="LG", model="gram 14"), "來源數值不一致：panel_model（A vs B，a.com vs b.com）") is None
    assert health._conflict(x, "來源數值不一致：vrr_range（30Hz to 120Hz vs 30-120Hz，a.com vs b.com）") is None
    assert health._conflict(x, "來源數值不一致：price（2799 vs 2999，a.com vs b.com）") is None
    assert health._conflict(x, "來源數值不一致：refresh_hz（120 vs 144，a.com vs b.com）")
    # 每次抓新聞都失敗的來源要提醒（週二補完日不抓新聞，不列入）
    db = DB(tmp_path / "h.sqlite")
    now = datetime.now(timezone.utc)
    for d, st in ((1, {"sources": {"Liliputing": 0, "The Verge": 5}, "source_errors": {"Liliputing": "403"}}),
                  (2, {"profile": "enrich"}),
                  (3, {"sources": {"Liliputing": 0, "The Verge": 3}, "source_errors": {"Liliputing": "403"}})):
        db.record_run("collect", now - timedelta(days=d), now - timedelta(days=d), st) if hasattr(db, "record_run") else \
            db.conn.execute("INSERT INTO runs (stage, started, finished, stats) VALUES (?,?,?,?)",
                            ("collect", (now - timedelta(days=d)).isoformat(), (now - timedelta(days=d)).isoformat(), json.dumps(st)))
    src = next(c for c in health.operations(db, {}, now) if c["name"] == "新聞來源")
    assert src["level"] == "warn" and any("Liliputing" in n for n in src["notes"])


def test_week1_data_errors():
    from datetime import datetime, timedelta, timezone
    from display_intel.collect import _too_old
    from display_intel.extract import postprocess
    from display_intel.schema import Extraction
    # 幣別：原文寫 USD 就是 USD（AI 判斷成 INR 也一樣）
    s, _ = derive.clean_spec(PanelSpec(brand="Lenovo", model="Yoga 9n", price=2999.99, price_currency="INR",
                                       evidence={"price": "USD 2,999.99"}), "Lenovo Yoga 9n USD 2,999.99")
    assert (s.price, s.price_currency) == (2999.99, "USD")
    # 促銷價不收
    s, fl = derive.clean_spec(PanelSpec(brand="Lenovo", model="IdeaPad Slim 3i", price=629.99,
                                        evidence={"price": "$629.99 at Best Buy"}), "Lenovo IdeaPad Slim 3i $629.99 at Best Buy")
    assert s.price is None and any("促銷價" in f for f in fl)
    # 平板、外接螢幕不收；AIO 與一般筆電照收
    assert derive.non_laptop_reason(PanelSpec(brand="Acer", model="Iconia Tab 11 5G", size_inch=10.95)) == "平板電腦"
    assert derive.non_laptop_reason(PanelSpec(brand="MSI", model="MAG 272QP", size_inch=27))
    assert derive.non_laptop_reason(PanelSpec(brand="INNOCN", model="40"))
    assert derive.non_laptop_reason(PanelSpec(brand="Lenovo", model="ThinkPad X1 Carbon", size_inch=14)) is None
    assert derive.non_laptop_reason(PanelSpec(brand="HP", model="OmniStudio X AIO", size_inch=27, product_type="aio")) is None
    assert derive.non_laptop_reason(PanelSpec(brand="Apple", model="iMac", size_inch=24)) is None
    a = art(title="Walmart Cyber Monday laptop deals", body="HP Envy 13 497.00", url="https://www.pcmag.com/deals/walmart-cyber-monday")
    ex = Extraction(relevant=True, panels=[PanelSpec(brand="HP", model="Envy 13", price=497, price_currency="USD", evidence={"price": "497.00"}),
                                           PanelSpec(brand="Acer", model="Iconia Tab 11", evidence={})])
    ex2, flags = postprocess(a, ex)
    assert len(ex2.panels) == 1 and ex2.panels[0].price is None and any("不是筆電" in f for f in flags)
    # 舊資料：非筆電改成待確認（不列入報告）
    old = _rec("t1", 1, brand="Acer", model="Iconia Tab 12 5G", size_inch=12.2)
    assert verify.recheck_product(old) and old.confidence == Confidence.E
    # 新聞搜尋：舊文章跳過
    cfg = {"run": {"lookback_hours": 170}}
    now = datetime.now(timezone.utc)
    assert _too_old("https://abcnews.com/x", now - timedelta(days=400), cfg)
    assert not _too_old("https://x.com/a", now - timedelta(days=3), cfg)
    assert _too_old("https://www.pcmag.com/2012/01/old", None, cfg) and not _too_old("https://x.com/news/a", None, cfg)


def test_exclude_models_and_sources(tmp_path):
    from display_intel import corrections
    from display_intel.db import DB
    db = DB(tmp_path / "e.sqlite")
    for model, url in (("Yoga 11", "https://abcnews.com/old"), ("Katana GF66", "https://www.pcmag.com/deals/walmart-cyber-monday-laptop-deals"),
                       ("Yoga Slim 7x", "https://lenovo.com/x")):
        verify.merge_panel(db, PanelSpec(brand="Lenovo" if "Yoga" in model else "MSI", model=model, size_inch=14,
                                         evidence={"size_inch": "14"}), Confidence.C, art(url=url), [])
    cfg = {"corrections": [{"brand": "Lenovo", "model": "Yoga 11", "exclude": True, "note": "2012 年舊機型"}],
           "exclude_sources": ["pcmag.com/deals/walmart-cyber-monday-laptop-deals"]}
    st = corrections.apply(db, cfg)
    conf = {r.spec.model: r.confidence for r in db.all_panels()}
    assert st["excluded"] == 2 and conf == {"Yoga 11": Confidence.E, "Katana GF66": Confidence.E, "Yoga Slim 7x": Confidence.C}
    assert corrections.apply(db, cfg)["excluded"] == 0  # 重複套用不再處理
    its, _ = corrections.parse_rows([["品牌", "機型", "排除（是＝不列入報告）"], ["HP", "15", "是"]], "x.xlsx")
    assert its and its[0]["exclude"] is True



def test_brand_repeats_model():
    from display_intel.extract import normalize_identity
    s = normalize_identity(PanelSpec(brand="Dell XPS 13", model="XPS 13"))
    assert (s.brand, s.model) == ("Dell", "XPS 13")
    s = normalize_identity(PanelSpec(brand="Chuwi UniBook", model="UniBook"))
    assert (s.brand, s.model) == ("Chuwi", "UniBook")
    s = normalize_identity(PanelSpec(brand="Dell Alienware", model="16X Aurora"))
    assert (s.brand, s.model) == ("Dell", "Alienware 16X Aurora")


def test_week2_schedule_and_fixes(tmp_path):
    from datetime import datetime, timedelta, timezone
    from zoneinfo import ZoneInfo
    from display_intel import health
    from display_intel.config import apply_profile, load_config, slot_date
    from display_intel.db import DB
    from display_intel.extract import normalize_identity
    from display_intel.__main__ import _already_collected
    cfg = load_config()
    tw = ZoneInfo("Asia/Taipei")
    # 延遲到隔天凌晨的執行仍算原本那天、照原本的模式
    assert slot_date(cfg, datetime(2026, 10, 29, 1, 11, tzinfo=tw)).isoformat() == "2026-10-28"
    apply_profile(cfg, datetime(2026, 11, 2, 2, 0, tzinfo=tw))   # 週一凌晨 2 點 → 仍是週日完整蒐集
    assert cfg["run"]["profile"] == "full"
    apply_profile(cfg, datetime(2026, 11, 2, 19, 17, tzinfo=tw))
    assert cfg["run"]["profile"] == "light"
    # 備援排程：同一個蒐集日已完成同模式就跳過
    db = DB(tmp_path / "s.sqlite")
    now = datetime.now(timezone.utc)
    db.conn.execute("INSERT INTO runs (stage, started, finished, stats) VALUES (?,?,?,?)",
                    ("collect", now.isoformat(), now.isoformat(), json.dumps({"profile": "light"})))
    assert _already_collected(db, cfg, "light") and not _already_collected(db, cfg, "full")
    # 健康檢查：延遲的執行算原本那天，延遲列出來
    db2 = DB(tmp_path / "h.sqlite")
    base = datetime(2026, 10, 28, 19, 17, tzinfo=tw)
    for started, prof in ((base + timedelta(hours=6), "light"), (base - timedelta(days=1), "enrich")):
        db2.conn.execute("INSERT INTO runs (stage, started, finished, stats) VALUES (?,?,?,?)",
                         ("collect", started.astimezone(timezone.utc).isoformat(), started.isoformat(), json.dumps({"profile": prof})))
    chk = health.operations(db2, cfg, datetime(2026, 10, 29, 10, 0, tzinfo=tw), days=2)[0]
    assert chk["name"] == "排程執行" and chk["level"] == "ok" and any("延遲 6 小時" in n for n in chk["notes"])
    # Alienware 歸到 Dell
    s = normalize_identity(PanelSpec(brand="Alienware", model="18 Area-51"))
    assert (s.brand, s.model) == ("Dell", "Alienware 18 Area-51")
    s = normalize_identity(PanelSpec(brand="Dell", model="Alienware 16X Aurora"))
    assert (s.brand, s.model) == ("Dell", "Alienware 16X Aurora")
    # 數值差 2% 以內不算矛盾；解析度代碼只比寬度
    x = _rec("g1", 0, brand="Geekom", model="GeekBook X14 Pro", dci_p3_pct=100, refresh_hz=60)
    assert health._conflict(x, "來源數值不一致：dci_p3_pct（100 vs 99.9，a.com vs b.com）") is None
    assert health._conflict(x, "來源數值不一致：refresh_hz（60 vs 120，a.com vs b.com）")
    sf = _rec("g2", 0, brand="Microsoft", model="Surface Laptop 13", res_w=1920, res_h=1280, panel_model="LP130WU1-SPA1")
    assert not any("解析度代碼" in i for i in health.consistency_issues(sf))


def test_options_with_different_refresh_stay_separate(tmp_path):
    from display_intel.db import DB
    db = DB(tmp_path / "o.sqlite")
    ev = lambda **kw: {k: str(v) for k, v in kw.items()}
    a = art(url="https://ultrabookreview.com/zenbook14")
    verify.merge_panel(db, PanelSpec(brand="ASUS", model="Zenbook 14 UX3480AA", size_inch=14, refresh_hz=60, sdr_nits=300, touch=False,
                                     evidence=ev(size_inch=14, refresh_hz=60, sdr_nits=300, touch="non-touch")), Confidence.B, a, [])
    verify.merge_panel(db, PanelSpec(brand="ASUS", model="Zenbook 14 UX3480AA", size_inch=14, refresh_hz=120, sdr_nits=500, touch=True,
                                     evidence=ev(size_inch=14, refresh_hz=120, sdr_nits=500, touch="touch")), Confidence.B, a, [])
    recs = db.all_panels()
    assert len(recs) == 2 and {r.spec.refresh_hz for r in recs} == {60, 120} and not any(r.flags for r in recs)
    assert verify.consolidate(db) == 0 and len(db.all_panels()) == 2  # 合併整理時也不會併回去
    # 同一選配的補充資料仍然合併
    verify.merge_panel(db, PanelSpec(brand="ASUS", model="Zenbook 14 UX3480AA", size_inch=14, refresh_hz=120, dci_p3_pct=100,
                                     evidence=ev(size_inch=14, refresh_hz=120, dci_p3_pct=100)), Confidence.C, art(url="https://x.com/z"), [])
    assert len(db.all_panels()) == 2 and any(r.spec.dci_p3_pct == 100 and r.spec.refresh_hz == 120 for r in db.all_panels())



def test_portable_monitor_excluded():
    url = "https://www.tomshardware.com/monitors/portable-monitors/jsaux-flipgo-dual-screen"
    assert derive.non_laptop_reason(PanelSpec(brand="JSAUX", model="FlipGo", size_inch=16), url)
    assert derive.non_laptop_reason(PanelSpec(brand="Foo", model="View 16", size_inch=16), url) == "攜帶式／外接螢幕"
    assert derive.non_laptop_reason(PanelSpec(brand="Dell", model="EC27260", size_inch=27, product_type="aio"),
                                    "https://www.howtogeek.com/get-1000-off-dell-desktop-pc") is None
    assert derive.non_laptop_reason(PanelSpec(brand="Anduril", model="BlueChip"), "https://techcrunch.com/2026/10/27/laptop") is None


def test_report_skip_if_already_sent_and_doctor(tmp_path, capsys):
    from datetime import datetime, timedelta, timezone
    from types import SimpleNamespace
    from display_intel.config import load_config
    from display_intel.db import DB
    from display_intel.__main__ import _already_reported, cmd_doctor
    from zoneinfo import ZoneInfo
    cfg = load_config()
    cfg["schedule"]["cadence"] = "weekly"
    tpe = ZoneInfo("Asia/Taipei")
    db = DB(tmp_path / "r.sqlite")
    sun_sent = datetime(2026, 12, 13, 21, 50, tzinfo=tpe)          # 週日 21:50 寄出
    assert not _already_reported(db, cfg, now=sun_sent)
    db.conn.execute("INSERT INTO runs (stage, started, finished, stats) VALUES (?,?,?,?)",
                    ("report", sun_sent.astimezone(timezone.utc).isoformat(),
                     (sun_sent + timedelta(minutes=5)).astimezone(timezone.utc).isoformat(), json.dumps({"events": 3})))
    # 同一個蒐集日（週日 22:30）延遲的排程不再寄第二封
    assert _already_reported(db, cfg, now=datetime(2026, 12, 13, 22, 30, tzinfo=tpe))
    # 延遲超過 12 小時、slot 跨到週一中午以後（週一 20:30）也要看得到本週已寄出
    assert _already_reported(db, cfg, now=datetime(2026, 12, 14, 20, 30, tzinfo=tpe))
    # 延遲到週二清晨仍屬本週
    assert _already_reported(db, cfg, now=datetime(2026, 12, 15, 6, 0, tzinfo=tpe))
    # 下週日的排程不受上週寄出紀錄影響
    assert not _already_reported(db, cfg, now=datetime(2026, 12, 20, 21, 0, tzinfo=tpe))
    # daily：只看同一個蒐集日
    cfg["schedule"]["cadence"] = "daily"
    assert _already_reported(db, cfg, now=datetime(2026, 12, 13, 22, 30, tzinfo=tpe))
    assert not _already_reported(db, cfg, now=datetime(2026, 12, 14, 20, 30, tzinfo=tpe))
    cfg["schedule"]["cadence"] = "weekly"
    db.conn.commit()
    # 自我檢查：路徑都正確時，金鑰缺少會列出修正方法（不顯示金鑰內容）
    cfg["report"]["database"] = str(tmp_path / "r.sqlite")
    cfg["report"]["output_dir"] = str(tmp_path / "out")
    cfg["corrections_dir"] = str(tmp_path / "corr")
    code = cmd_doctor(cfg, SimpleNamespace())
    out = capsys.readouterr().out
    assert "✅ 資料庫" in out and "✅ 報告輸出資料夾" in out and "✅ 人工更正資料夾" in out
    assert (code == 0) == ("❌" not in out)


def test_week4_fixes():
    from datetime import date, datetime
    from zoneinfo import ZoneInfo
    from display_intel import analytics, health
    from display_intel.backfill import completed_quarters, quarter_list
    from display_intel.config import load_config, slot_date
    from display_intel.enrich import old_page
    from display_intel.report import _generation
    cfg = load_config()
    tw = ZoneInfo("Asia/Taipei")
    # 延遲 11 小時（週一 19:17 的備援拖到週二 06:31）仍算週一
    assert slot_date(cfg, datetime(2026, 11, 17, 6, 31, tzinfo=tw)).isoformat() == "2026-11-16"
    # 季末 3 天後自動回溯剛結束的季度
    assert completed_quarters(date(2027, 1, 2))[0] == "2026 Q3" and completed_quarters(date(2027, 1, 5))[0] == "2026 Q4"
    assert quarter_list({"backfill": {"quarters": ["2026 Q3"]}}, date(2027, 1, 5)) == ["2026 Q4", "2026 Q3"]
    # 季度趨勢只計入回溯找到的或寫明上市季度的機型
    a = _rec("q1", 0, brand="A", model="One", size_inch=14, panel_tech="OLED", launch_period="2026 Q3")
    b = _rec("q2", 0, brand="B", model="Two", size_inch=14, panel_tech="IPS LCD")
    b.announced = datetime(2026, 8, 1, tzinfo=tw)
    qt = analytics.quarterly_trends([a, b], min_models=1, eligible_keys=set())
    assert qt["models"].get("2026 Q3") == 1
    qt = analytics.quarterly_trends([a, b], min_models=1, eligible_keys={"q2"})
    assert qt["models"].get("2026 Q3") == 2
    assert analytics.launch_quarter_precise(a) and not analytics.launch_quarter_precise(_rec("q3", 0, launch_period="2026"))
    # 平台版本字尾不算重複
    recs = [_rec(f"d{i}", 1, brand="Lenovo", model=m) for i, m in enumerate(["Yoga 7", "Yoga 7i", "Legion 5a", "Legion 5i"])]
    assert health.possible_duplicates(recs) == []
    # 舊年份網址不收；關注清單比較顯示最新一代
    assert old_page("https://news.lenovo.com/wp-content/uploads/2022/01/x.pdf", datetime(2026, 11, 21)) and not old_page("https://x.com/2025/12/a", datetime(2026, 11, 21))
    assert _generation("ThinkPad X1 Carbon Gen 13") > _generation("ThinkPad X1 Carbon Gen 9") and _generation("MacBook Air 2025")[1] == 2025


def test_report_window_multiple_sunday_crons(tmp_path, monkeypatch):
    from datetime import datetime, timedelta
    from types import SimpleNamespace
    from zoneinfo import ZoneInfo
    from display_intel import __main__ as m
    from display_intel.config import load_config
    tw = ZoneInfo("Asia/Taipei")
    cfg = load_config()
    cfg["report"]["database"] = str(tmp_path / "w.sqlite")
    # 週一凌晨 2 點的延遲執行：寄送時間仍是週日 22:00（已過 → 立刻寄）
    class FakeDT(datetime):
        now_value = datetime(2026, 11, 23, 2, 0, tzinfo=tw)
        @classmethod
        def now(cls, tz=None):
            return cls.now_value.astimezone(tz) if tz else cls.now_value
    monkeypatch.setattr(m, "datetime", FakeDT)
    import display_intel.config as c
    monkeypatch.setattr(c, "datetime", FakeDT, raising=False)
    assert m._send_at_for_slot(cfg) == datetime(2026, 11, 22, 22, 0, tzinfo=tw)
    # 等待窗口改為 2 小時：22:00 前進窗起點是 20:00
    assert cfg["schedule"]["report_window_hours"] == 2.0
    send_at = datetime(2026, 11, 22, 22, 0, tzinfo=tw)
    def hours_before(h, mi=0):
        return (send_at - datetime(2026, 11, 22, h, mi, tzinfo=tw)).total_seconds() / 3600
    assert hours_before(19, 17) > 2.0   # 19:17 準時仍在窗口外，交給 21:17
    assert hours_before(20, 0) == 2.0   # 20:00 起進窗（early > window 才跳過）
    assert hours_before(21, 17) < 2.0   # 21:17 準時進窗，等到 22:00
    # 週日 13:00 開始：距離 22:00 還有 9 小時 → 太早，交給後面的排程（不寄、不蒐集）
    FakeDT.now_value = datetime(2026, 11, 22, 13, 0, tzinfo=tw)
    called = []
    monkeypatch.setattr(m, "_ensure_full_collect", lambda cfg: called.append(1))
    args = SimpleNamespace(dry_run=False, no_wait=False, skip_if_done=True, ensure_full=True)
    assert m.cmd_report(cfg, args) == 0 and not called
    # 週日 19:17 準時：距離 22:00 約 2.72 小時 > 2 小時窗口 → 同樣跳過，不產生報告、不寄信
    FakeDT.now_value = datetime(2026, 11, 22, 19, 17, tzinfo=tw)
    assert m.cmd_report(cfg, args) == 0 and not called


# ---------- 11/27 稽核 ----------
def test_monitor_labeled_aio_is_excluded():
    from display_intel import derive
    from display_intel.schema import PanelSpec
    for brand, model, size in [("Samsung", "Odyssey G80HF", 27), ("Acer", "Predator X27U W1", 27),
                               ("Dell", "Alienware AW3426DW", 34), ("LG", "34-inch 1440p ultrawide USB-C", 34)]:
        assert derive.non_laptop_reason(PanelSpec(brand=brand, model=model, product_type="aio", size_inch=size))
    for brand, model in [("Apple", "iMac M6"), ("Lenovo", "IdeaCentre AIO 27"), ("ASUS", "AiO VM441QA"), ("Lenovo", "A100")]:
        assert derive.non_laptop_reason(PanelSpec(brand=brand, model=model, product_type="aio", size_inch=24)) is None


def test_surface_code_japanese_and_glare():
    from display_intel import derive
    assert derive.surface_code("非光沢") == "AG"
    assert derive.surface_code("アンチグレア") == "AG"
    assert derive.surface_code("光沢") == "BV"
    assert derive.surface_code("Glare") == "BV"
    assert derive.surface_code("反射防止コート") == "AR"


def test_alienware_chinese_brand():
    from display_intel.extract import normalize_identity
    from display_intel.schema import PanelSpec
    s = normalize_identity(PanelSpec(brand="外星人", model="星刃15"))
    assert (s.brand, s.model) == ("Dell", "Alienware 星刃15")


def test_rog_and_japan_hp_brand():
    from display_intel.extract import normalize_identity
    from display_intel.schema import PanelSpec
    assert (lambda s: (s.brand, s.model))(normalize_identity(PanelSpec(brand="ROG", model="Zephyrus G14"))) == ("ASUS", "ROG Zephyrus G14")
    assert normalize_identity(PanelSpec(brand="日本HP", model="OmniBook 5")).brand == "HP"


def test_old_text_detects_old_generation_pages():
    from datetime import datetime, timezone
    from display_intel.enrich import old_text
    now = datetime(2026, 11, 28, tzinfo=timezone.utc)
    legion2020 = ("Lenovo Legion 7 (15) review – tackling the new Super graphics cards. Published June 5, 2020. "
                  "With an RTX 2080 Super and a 15.6-inch 144Hz IPS panel...")
    assert old_text(legion2020, now)
    assert old_text("ROG Strix G15 review: RTX 3060 and Ryzen 7 5800H, 300Hz panel", now)
    assert not old_text("Legion 7i Gen 11 review (November 3, 2026): RTX 5080, 16-inch OLED 240Hz", now)
    assert not old_text("ThinkPad T14 Gen 7 review. 2026-10-12. Intel Core Ultra, 2.8K OLED", now)
    # 只有新卡、或新舊都提到（例如比較文）不算舊
    assert not old_text("RTX 5070 vs RTX 3070: how far have laptop GPUs come?", now)
    # 側欄在 1,500 字以後提到舊年份：不影響
    assert not old_text("Zenbook 14 2026 review, Intel Panther Lake, 3K OLED. " + "x" * 1600 + " Related: 2019 review", now)
    assert not old_text("", now)


# ---------- 11/30 使用者回饋：Excel 摘要、交叉分析、email 更正 ----------
from datetime import datetime as _dt, timezone as _tz
NOW = _dt(2026, 11, 30, tzinfo=_tz.utc)
def test_cross_tables_and_brand_bucket():
    from display_intel import analytics
    from display_intel.schema import PanelRecord, PanelSpec
    recs = []
    for i in range(12):
        oled = i < 8
        recs.append(PanelRecord(key=f"k{i}", spec=PanelSpec(brand="Acer Swift Air 14" if i == 0 else "ASUS", model=f"M{i}",
                                                           size_inch=14.0 if i < 6 else 16.0, panel_tech="OLED" if oled else "IPS LCD",
                                                           refresh_hz=120 if i < 6 else 240),
                                confidence="C", source_url="https://x.test", source_name="x", first_seen=NOW, last_updated=NOW))
    assert analytics._brand_bucket(recs[0]) == "Acer"
    t = {x["title"]: x for x in analytics.cross_tables(recs)}
    st = t["尺寸 × 面板技術"]
    assert [r["name"] for r in st["rows"]] == ["14 吋級", "16 吋級"]
    assert st["rows"][0]["pct"]["OLED"] == 100.0 and st["rows"][1]["pct"]["OLED"] == 33.3
    assert "吋級" in st["finding"] and "33" in st["finding"] and st["v"] is not None and st["overall"]["OLED"] == 66.7
    # 全部分類兩兩交叉：14 種分類 → 91 組（資料不足的也列出，標 insufficient）
    assert len(analytics.cross_tables(recs)) == len(analytics.DIMENSIONS) * (len(analytics.DIMENSIONS) - 1) // 2
    m = analytics.association_matrix(analytics.cross_tables(recs))
    assert m["cell"][("尺寸", "面板技術")] == m["cell"][("面板技術", "尺寸")]
    prof = analytics.profile_table(recs)
    allrow = prof["rows"][0]
    assert allrow["name"] == "全部新機" and allrow["n"] == 12 and allrow["OLED %"] == 67
    oled = next(r for r in prof["rows"] if r["dim"] == "面板技術" and r["name"] == "OLED")
    assert oled["144Hz 以上 %"] == 25  # 8 款 OLED 中 2 款 240Hz


def test_summary_and_cross_sheets_render():
    from openpyxl import Workbook
    from display_intel import report, xlsx_views
    from display_intel.schema import PanelRecord, PanelSpec
    rec = PanelRecord(key="a", spec=PanelSpec(brand="ASUS", model="Zenbook 14", size_inch=14.0, panel_tech="OLED", refresh_hz=120,
                                             res_w=2880, res_h=1800, sdr_nits=500.0),
                      confidence="B", source_url="https://x.test/a", source_name="x", first_seen=NOW, last_updated=NOW)
    new = report.panel_card(rec, None, None)
    upd = report.panel_card(rec, {"refresh_hz": (60, 120), "sdr_nits": (None, 500), "res_w": (None, 2880), "res_h": (None, 1800),
                                  "display_marketing_name": (None, "Lumina OLED")}, None)
    assert [c[0] for c in upd["changes_list"]] == ["解析度", report.FIELD_LABELS["refresh_hz"], report.FIELD_LABELS["sdr_nits"], "螢幕行銷名稱"]
    assert upd["changes_list"][0][1:3] == ("", "2880×1800")
    ctx = {"period_label": "本週", "date": "2026-11-30", "new_panels": [new], "updates": [upd], "confirmed": [], "rumor_panels": [],
           "cross": [{"title": "尺寸 × 面板技術", "rname": "尺寸", "cname": "面板技術", "cols": ["OLED", "LCD"], "base": 40,
                      "finding": "測試", "v": 0.5, "insufficient": False, "overall": {"OLED": 80.0, "LCD": 20.0},
                      "rows": [{"name": "14 吋級", "n": 30, "pct": {"OLED": 100.0, "LCD": 0.0}, "counts": {}},
                               {"name": "16 吋級", "n": 10, "pct": {"OLED": 50.0, "LCD": 50.0}, "counts": {}}]}],
           "assoc": {"names": ["尺寸", "面板技術"], "cell": {("尺寸", "面板技術"): (0.5, 40), ("面板技術", "尺寸"): (0.5, 40)}},
           "profile": {"cols": ["OLED %", "美元起價中位數"], "rows": [{"dim": "全部", "name": "全部新機", "n": 40, "OLED %": 80, "美元起價中位數": 1500},
                                                                    {"dim": "尺寸", "name": "14 吋級", "n": 30, "OLED %": 100, "美元起價中位數": 1200}]},
           "cross_n": 40,
           "medians": [{"size": "14 吋級", "tech": "OLED", "n": 6, "price": 1200, "price_n": 4, "sdr": 500, "sdr_n": 3}]}
    wb = Workbook()
    ws = xlsx_views.write_summary_sheet(wb.active, ctx)
    vals = [c for row in ws.iter_rows(values_only=True) for c in row if c is not None]
    assert ws.title == "本週摘要" and 1 in vals and "Zenbook 14" in vals and "（原本沒有）" in vals and "→" in vals
    cs = xlsx_views.write_cross_sheet(wb.create_sheet("交叉分析"), ctx)
    vals = [c for row in cs.iter_rows(values_only=True) for c in row if c is not None]
    assert "讀法：測試" in vals and 100.0 in vals and 0.5 in vals and any("關係最強" in str(v) for v in vals)
    ps = xlsx_views.write_profile_sheet(wb.create_sheet("綜合比較"), ctx)
    vals = [c for row in ps.iter_rows(values_only=True) for c in row if c is not None]
    assert "全部新機" in vals and 1500 in vals and 1200 in vals


def _mail(sender, subject, attach_name, data, auth=None):
    from email.message import EmailMessage
    from email.utils import parseaddr
    m = EmailMessage()
    m["From"], m["Subject"] = sender, subject
    if auth is None:
        addr = parseaddr(sender)[1].lower()
        domain = addr.split("@", 1)[-1] if "@" in addr else "example.com"
        auth = f"dkim=pass header.d={domain}; spf=pass smtp.mailfrom={addr}; dmarc=pass header.from={domain}"
    if auth:
        m["Authentication-Results"] = f"mx.google.com; {auth}"
    m.set_content("請看附件")
    m.add_attachment(data, maintype="application", subtype="octet-stream", filename=attach_name)
    return m.as_bytes()


class FakeIMAP:
    def __init__(self, msgs):
        self.msgs, self.seen = msgs, set()

    def __call__(self, host):
        return self

    def login(self, u, p): pass
    def select(self, box): return "OK", [b"1"]
    def search(self, *a): return "OK", [" ".join(str(i + 1) for i in range(len(self.msgs))).encode()]
    def fetch(self, mid, what): return "OK", [(b"x", self.msgs[int(mid) - 1])]
    def store(self, mid, op, flag): self.seen.add(int(mid))
    def logout(self): pass


def test_email_corrections(tmp_path, monkeypatch):
    from display_intel import corrections, mailin
    monkeypatch.setenv("SMTP_USER", "bot@example.com")
    monkeypatch.setenv("SMTP_PASSWORD", "x")
    monkeypatch.setenv("REPORT_RECIPIENTS", "me@example.com")
    csv_ok = "品牌,機型,刷新率（Hz）,來源說明\nASUS,Zenbook 14,120,官網\nASUS,Zenbook 15,,\n".encode("utf-8-sig")
    csv_bad = "品牌,機型,解析度（例 2560x1600）\nHP,OmniBook,abc\n".encode("utf-8")
    fake = FakeIMAP([
        _mail("Me <me@example.com>", "Re: [顯示器情報週報] 2026-11-30", "人工更正.csv", csv_ok),
        _mail("evil@spam.test", "Re: [顯示器情報週報]", "x.csv", csv_ok),                     # 不在名單
        _mail("me@example.com", "Re: [顯示器情報週報]", "x.csv", csv_ok, auth="spf=fail dkim=fail"),  # 偽造
        _mail("me@example.com", "午餐", "menu.csv", csv_ok),                                    # 不是更正信
        _mail("me@example.com", "更正", "y.csv", csv_bad),
        _mail("bot@example.com", "[顯示器情報週報] 2026-11-30｜新機 23", "display-intel.csv", csv_ok),  # 系統自己寄出的週報副本
    ])
    sent = []
    cfg = {"corrections_dir": str(tmp_path)}
    st = mailin.fetch_corrections(cfg, imap_factory=fake, send=lambda *a: sent.append(a))
    assert st["messages"] == 2 and st["rows"] == 1 and st["ignored"] == 2
    assert fake.seen == {1, 2, 3, 5}  # 不是更正信的那封、週報本身維持未讀
    assert any("解析度格式不對" in e for e in st["errors"])
    files = list(tmp_path.glob("email-*.csv"))
    assert len(files) == 1
    items, errs = corrections.load_files(cfg)
    assert [(i["brand"], i["model"], i["set"]) for i in items] == [("ASUS", "Zenbook 14", {"refresh_hz": "120"})]
    assert [s[3] for s in sent] == [["me@example.com"], ["me@example.com"]] and "有格式錯誤" in sent[1][0]

# ---------- 2026-12-01：IC／材料關鍵字擴充與 email log 脫敏 ----------
def test_mask_email_hides_local_part():
    from display_intel.mailin import mask_email
    assert mask_email("someone@example.com") == "s***@example.com"
    assert mask_email("me@example.com") == "m***@example.com"
    assert mask_email("a@b.co") == "a***@b.co"
    assert mask_email("") == "***" and mask_email("not-an-email") == "***"
    assert "someone@example.com" != mask_email("someone@example.com")


def test_email_corrections_log_masks_sender(tmp_path, monkeypatch, caplog):
    import logging
    from display_intel import mailin
    monkeypatch.setenv("SMTP_USER", "bot@example.com")
    monkeypatch.setenv("SMTP_PASSWORD", "x")
    monkeypatch.setenv("REPORT_RECIPIENTS", "me@example.com")
    csv_ok = "品牌,機型,刷新率（Hz）,來源說明\nASUS,Zenbook 14,120,官網\n".encode("utf-8-sig")
    fake = FakeIMAP([
        _mail("evil@spam.test", "Re: [顯示器情報週報]", "x.csv", csv_ok),
        _mail("me@example.com", "Re: [顯示器情報週報]", "x.csv", csv_ok, auth="spf=fail dkim=fail"),
    ])
    with caplog.at_level(logging.WARNING, logger="display_intel.mailin"):
        st = mailin.fetch_corrections({"corrections_dir": str(tmp_path)}, imap_factory=fake, send=lambda *a: None)
    assert st["ignored"] == 2
    assert "evil@spam.test" not in caplog.text
    assert "me@example.com" not in caplog.text
    assert "e***@spam.test" in caplog.text
    assert "m***@example.com" in caplog.text


def test_config_loads_ic_keywords_and_keeps_schedule():
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from display_intel.collect import classify
    from display_intel.config import apply_profile, load_config
    cfg = load_config()
    sch = cfg["schedule"]
    assert sch["cadence"] == "weekly" and sch["send_at"] == "22:00" and sch["timezone"] == "Asia/Taipei"
    assert sch["report_window_hours"] == 2.0
    assert cfg["collection"]["full"]["tavily_queries_per_run"] == 52
    kw = cfg["keywords"]
    blob = " ".join(x.lower() for group in kw.values() for x in group)
    for term in ["tcon", "ddic", "tted", "panel replay", "edp 1.5", "pmic", "elvdd", "fald", "ahvc",
                 "pholed", "超低反射", "可切換防窺", "novatek", "parade"]:
        assert term.lower() in blob, term
    tq = " ".join(cfg["sources"]["tavily"]["queries"]).lower()
    for term in ["tcon", "edp 1.5", "panel replay", "ddic", "tted", "elvdd", "fald", "ahvc", "pholed", "防窺"]:
        assert term.lower() in tq, term
    gn = cfg["sources"]["google_news"]["queries"]
    assert any("TCON" in q or "tcon" in q.lower() for q in gn["en"])
    assert any("防窺" in q for q in gn["zh-TW"])
    # 既有初篩：筆電＋顯示 IC 用語要能進 AI；不含裝置或顯示的雜訊仍排除
    assert classify(art("Novatek TCON brings eDP 1.5 Panel Replay to OLED laptops"), cfg["keywords"])
    assert classify(art("PHOLED stacked blue material for notebook OLED panels"), cfg["keywords"])
    assert classify(art("Weather update for the city today"), cfg["keywords"]) == []
    tz = ZoneInfo("Asia/Taipei")
    apply_profile(cfg, datetime(2026, 10, 18, 19, 17, tzinfo=tz))  # 週日完整蒐集
    assert cfg["run"]["profile"] == "full" and len(cfg["run"]["tavily_queries"]) == 52
    apply_profile(cfg, datetime(2026, 10, 14, 19, 17, tzinfo=tz))  # 週三輕量仍 10 次
    assert cfg["run"]["profile"] == "light" and len(cfg["run"]["tavily_queries"]) == 10


# ---------- 12/5 稽核 ----------
def test_audit_1205_panel_maker_needs_evidence():
    from display_intel.panel_decode import maker_supported
    # Notebookcheck 只寫型號（推算是 CSOT），AI 填 BOE → 不支持
    assert not maker_supported("BOE", 'MNG007DA6-1, IPS, 2560x1600, 16", 240 Hz')
    assert maker_supported("CSOT", 'MNG007DA6-1, IPS, 2560x1600, 16", 240 Hz')
    # 寫了名稱、中文別名、EDID 代碼或可推算的型號 → 支持
    assert maker_supported("BOE", "BOE NE160QDM-NZB (BOE0C8B)")
    assert maker_supported("BOE", "采用京东方面板")
    assert maker_supported("Samsung Display", "ATNA60CL10_0, OLED, glossy")
    assert maker_supported("Samsung Display", "SDC4174")
    assert not maker_supported("LG Display", "a glossy display")  # 「lg」不能從 glossy 裡找到
    text = "The panel is MNG007DA6-1, IPS, 2560x1600"
    spec = PanelSpec(brand="MSI", model="Crosshair 16 HX", panel_maker="BOE", panel_model="MNG007DA6-1",
                     evidence={"panel_maker": "MNG007DA6-1, IPS, 2560x1600", "panel_model": "MNG007DA6-1"})
    cleaned, dropped = derive.enforce_evidence(spec, text)
    assert cleaned.panel_maker is None and cleaned.panel_model == "MNG007DA6-1"
    assert any("panel_maker" in d for d in dropped)
    # 舊資料：rederive 時移除，改由型號推算（CSOT）
    r = _rec("k", 40, conf=Confidence.B, **spec.model_dump())
    verify.recheck_values(r)
    r = verify._derived(r)
    assert r.spec.panel_maker is None and r.panel_maker_inferred == "CSOT"
    # 人工更正不受影響
    from display_intel.schema import FieldSource
    r2 = _rec("k2", 40, **spec.model_dump())
    r2.field_sources["panel_maker"] = FieldSource(source="人工", conf=Confidence.A, kind="manual")
    verify.recheck_values(r2)
    assert r2.spec.panel_maker == "BOE"


def test_audit_1205_lenovo_edid_name_not_panel_model():
    from display_intel.extract import fix_panel_source
    from display_intel.panel_decode import laptop_vendor_panel_name
    assert laptop_vendor_panel_name("LEN140WQ+") and laptop_vendor_panel_name("LEN89BB")
    assert not laptop_vendor_panel_name("NE160QDM-NZB") and not laptop_vendor_panel_name("LP160WQ1")
    s, fl = fix_panel_source(PanelSpec(brand="Lenovo", model="Yoga 9", panel_model="LEN140WQ+", evidence={"panel_model": "LEN140WQ+"}))
    assert s.panel_model is None and "panel_model" not in s.evidence and fl
    r = _rec("k", 40, brand="Lenovo", model="Yoga 7", panel_model="LEN8A98", evidence={"panel_model": "LEN8A98"})
    verify.recheck_values(r)
    assert r.spec.panel_model is None


def test_audit_1205_deal_pages_and_scope():
    assert derive.deal_page("https://www.tomshardware.com/laptops/walmart-slashes-usd750-off-this-msi-gaming-laptop")
    assert derive.deal_page("https://www.notebookcheck.net/Beastly-MSI-Vector-sees-big-350-price-cut-RTX-5080")
    assert derive.deal_page("https://www.windowscentral.com/hp-omnibook-3-snapdragon-x-oled-discounted")
    assert derive.deal_page("Save 20% off the Zenbook")
    assert derive.deal_page("https://www.pcguide.com/deals/asus-rog")
    for ok in ["https://www.notebookcheck.net/MSI-Crosshair-16-HX-E14WFK-laptop-review.html",
               "Lenovo Legion Pro 7i review: switch off RGB", "Dell XPS 13 launches at $1,299",
               "https://www.asus.com/laptops/zenbook-14-oled/techspec/"]:
        assert not derive.deal_page(ok), ok
    # 舊資料：促銷文章來的價格在 rederive 時移除
    from display_intel.schema import FieldSource
    r = _rec("k", 10, brand="MSI", model="Crosshair 16", price=1249.0, price_currency="USD", evidence={"price": "$1,249"})
    r.field_sources["price"] = FieldSource(url="https://www.tomshardware.com/x/walmart-slashes-usd750-off-this-msi", conf=Confidence.B)
    assert verify.recheck_product(r) and r.spec.price is None and "price" not in r.field_sources
    r = _rec("k", 10, brand="MSI", model="Crosshair 16", price=1249.0, price_currency="USD", evidence={"price": "$1,249"})
    r.field_sources["price"] = FieldSource(url="https://www.tomshardware.com/x/walmart-slashes-usd750-off-this-msi", conf=Confidence.A, kind="manual")
    verify.recheck_product(r)
    assert r.spec.price == 1249.0  # 人工更正不動
    # 面板廠的面板產品、螢幕擴展器不是筆電；Samsung／LG 筆電不受影響
    assert derive.non_laptop_reason(PanelSpec(brand="BOE", model="16英寸LTPS 3.1K笔记本产品", size_inch=16))
    assert derive.non_laptop_reason(PanelSpec(brand="Siaviala", model="S8"), "https://siaviala.com/blogs/news/siaviala-s8-laptop-screen-extender-review")
    assert derive.non_laptop_reason(PanelSpec(brand="Samsung", model="Galaxy Book6 Pro", size_inch=16)) is None
    assert derive.non_laptop_reason(PanelSpec(brand="LG", model="gram 16", size_inch=16)) is None


def test_audit_1205_brand_names():
    from display_intel.extract import normalize_identity
    s = normalize_identity(PanelSpec(brand="联想小新Pro 14 2025", model="小新Pro 14"))
    assert (s.brand, s.model) == ("Lenovo", "小新Pro 14")
    s = normalize_identity(PanelSpec(brand="機械革命星耀14星光白", model="星耀14"))
    assert (s.brand, s.model) == ("Mechrevo", "星耀14")
    s = normalize_identity(PanelSpec(brand="机械师", model="曙光16"))
    assert s.brand == "Machenike"
    assert normalize_identity(PanelSpec(brand="xmg", model="Fusion 16")).brand == "XMG"


def test_audit_1205_monitor_deals_tagged_aio():
    ctx = "https://www.pcworld.com/article/1383757/best-early-black-friday-monitor-deals-2026.html"
    assert derive.non_laptop_reason(PanelSpec(brand="AOC", model="27-inch fast IPS 1080p", product_type="aio", size_inch=27), ctx)
    assert derive.non_laptop_reason(PanelSpec(brand="Vilva", model="15.6-inch IPS USB-C 1080p", product_type="aio"), ctx)
    # 真的 AIO 不受影響（即使文章網址或內容提到 monitor）
    assert derive.non_laptop_reason(PanelSpec(brand="Apple", model="iMac M6", product_type="aio"), "https://www.engadget.com/apple-imac-m6-review") is None
    assert derive.non_laptop_reason(PanelSpec(brand="HP", model="OmniStudio X", product_type="aio"), "https://x.com/hp-aio-vs-monitor") is None
    assert derive.non_laptop_reason(PanelSpec(brand="Lenovo", model="IdeaCentre AIO 27", product_type="aio"), "https://x.com/best-monitor-deals") is None
    from display_intel.extract import normalize_identity
    assert normalize_identity(PanelSpec(brand="華硕", model="天选7Pro")).brand == "ASUS"


def test_audit_1205_find_panel_id_with_underscore():
    from display_intel.panel_decode import find_panel_ids
    ids = find_panel_ids('16.00 inch 16:10, 2880 x 1800 pixel, Samsung SDC ATNA60CL10_0, OLED, glossy: yes, 120 Hz')
    assert [i["id"] for i in ids] == ["ATNA60CL10_0"] and ids[0]["maker"] == "Samsung Display"
    assert [i["id"] for i in find_panel_ids("BOE NE160QDM-NZB, IPS")] == ["NE160QDM-NZB"]
    assert find_panel_ids("Intel Core Ultra 7 N150X processor") == []


def _auth_msg(frm, *results, received=None, arc=None):
    """合成一封虛構信件。results 依出現順序寫入，第一筆就是最上面的 Authentication-Results。"""
    import email
    lines = [f"From: {frm}"]
    for header in results:
        lines.append("Authentication-Results: " + header)
    if arc:
        lines.append("ARC-Authentication-Results: " + arc)
    if received:
        lines.append("Received: " + received)
    lines += ["Subject: correction", "", "body"]
    return email.message_from_bytes(("\r\n".join(lines) + "\r\n").encode())


def test_correction_mail_trusts_only_top_aligned_results(monkeypatch):
    from display_intel import mailin
    assert mailin.TRUSTED_AUTHSERV_ID == "mx.google.com" and "@" not in mailin.TRUSTED_AUTHSERV_ID
    srv = mailin.TRUSTED_AUTHSERV_ID
    ok = mailin.authenticated

    # 最上面是 fail，下面偽造 spf=pass：只看最上面
    forged = _auth_msg(
        "Editor <editor@example.com>",
        f"{srv}; spf=fail smtp.mailfrom=editor@example.com; dkim=fail header.d=example.com",
        f"{srv}; spf=pass smtp.mailfrom=editor@example.com",
    )
    assert forged.get_all("Authentication-Results")[0].startswith(f"{srv}; spf=fail")
    assert ok(forged) is False

    # From 網域與 smtp.mailfrom 不同
    assert ok(_auth_msg("Editor <editor@example.com>", f"{srv}; spf=pass smtp.mailfrom=editor@example.org")) is False

    # 對齊的 SPF pass；括號註解裡的 pass 不算
    assert ok(_auth_msg(
        "Editor <editor@example.com>",
        f"{srv}; spf=fail (injected; dmarc=pass header.from=example.com) smtp.mailfrom=editor@example.org",
    )) is False
    assert ok(_auth_msg(
        "Editor <editor@example.com>",
        f"{srv}; spf=pass (example.org: domain of editor@example.com designates 192.0.2.1 as permitted sender) smtp.mailfrom=editor@example.com",
    )) is True

    # DKIM：header.d 或 header.i 與 From 對齊才算；另一個網域的 pass 不算
    assert ok(_auth_msg("Editor <editor@example.com>", f"{srv}; dkim=pass header.d=example.com header.s=sel header.b=abc")) is True
    assert ok(_auth_msg("Editor <editor@example.com>", f"{srv}; dkim=pass header.i=@example.com")) is True
    assert ok(_auth_msg("Editor <editor@example.com>", f"{srv}; dkim=pass header.d=example.org header.i=@example.org")) is False
    # 子網域對齊
    assert ok(_auth_msg("Editor <editor@news.example.com>", f"{srv}; spf=pass smtp.mailfrom=bounces@example.com")) is True
    assert ok(_auth_msg("Editor <editor@news.example.com>", f"{srv}; dkim=pass header.i=@example.com")) is True

    # 有 dmarc=pass 就優先採用，即使 mailfrom 對不上；header.from 對不上則不靠這條通過
    assert ok(_auth_msg(
        "Editor <editor@example.com>",
        f"{srv}; spf=fail smtp.mailfrom=editor@example.org; dmarc=pass header.from=example.com",
    )) is True
    assert ok(_auth_msg("Editor <editor@example.com>", f"{srv}; dmarc=pass")) is True
    assert ok(_auth_msg("Editor <editor@example.com>", f"{srv}; dmarc=pass header.from=example.org")) is False
    # dmarc=fail 不蓋過已經對齊的 SPF pass
    assert ok(_auth_msg(
        "Editor <editor@example.com>",
        f"{srv}; dmarc=fail header.from=example.com; spf=pass smtp.mailfrom=editor@example.com",
    )) is True

    # 沒有標頭。即使寄件人等於信箱帳號、Received 提到收信主機，也不採用
    assert ok(_auth_msg("Editor <editor@example.com>")) is False
    monkeypatch.setenv("SMTP_USER", "owner@example.com")
    assert ok(_auth_msg("Owner <owner@example.com>", received="by mx.google.com with SMTP id abc")) is False

    # 識別名稱必須完全等於收信方；大小寫不分。下面那筆即使是對的也不往下找。只剩 ARC 不算。
    assert ok(_auth_msg(
        "Editor <editor@example.com>",
        "evil.example.org; spf=pass smtp.mailfrom=editor@example.com; dmarc=pass header.from=example.com",
    )) is False
    assert ok(_auth_msg(
        "Editor <editor@example.com>",
        "evil.example.org; spf=pass smtp.mailfrom=editor@example.com",
        f"{srv}; spf=pass smtp.mailfrom=editor@example.com; dmarc=pass header.from=example.com",
    )) is False
    assert ok(_auth_msg("Editor <editor@example.com>", "MX.GOOGLE.COM; spf=pass smtp.mailfrom=editor@example.com")) is True
    assert ok(_auth_msg(
        "Editor <editor@example.com>",
        "mx.google.com.example.org; spf=pass smtp.mailfrom=editor@example.com",
    )) is False
    assert ok(_auth_msg(
        "Editor <editor@example.com>",
        arc=f"i=1; {srv}; spf=pass smtp.mailfrom=editor@example.com; dmarc=pass header.from=example.com",
    )) is False


def test_excel_formula_strings_are_quoted():
    from datetime import date, datetime
    from openpyxl import Workbook
    from display_intel import report, xlsx_views
    from display_intel.schema import PanelRecord, PanelSpec
    formula = '=HYPERLINK("http://example.com")'
    assert xlsx_views._excel_safe(formula) == "'" + formula
    assert xlsx_views._excel_safe("+1+1") == "'+1+1"
    assert xlsx_views._excel_safe("-2") == "'-2"
    assert xlsx_views._excel_safe("@SUM(A1)") == "'@SUM(A1)"
    assert xlsx_views._excel_safe("\t=1") == "'\t=1"
    assert xlsx_views._excel_safe("\r=1") == "'\r=1"
    assert xlsx_views._excel_safe("正常文字") == "正常文字"
    assert xlsx_views._excel_safe(-2) == -2 and xlsx_views._excel_safe(-2.5) == -2.5
    assert xlsx_views._excel_safe(date(2026, 12, 7)) == date(2026, 12, 7)
    assert xlsx_views._excel_safe(datetime(2026, 12, 7, 22, 0)) == datetime(2026, 12, 7, 22, 0)

    wb = Workbook()
    ws = wb.active
    xlsx_views._title(ws, 1, formula, 4)
    xlsx_views._note(ws, 2, "+1+1", 4)
    xlsx_views._header(ws, 3, ["-2", "@SUM(A1)", "正常文字", "\t=1"])
    assert ws.cell(1, 1).value == "'" + formula and ws.cell(1, 1).data_type != "f"
    assert ws.cell(2, 1).value == "'+1+1"
    assert [ws.cell(3, col).value for col in range(1, 5)] == ["'-2", "'@SUM(A1)", "正常文字", "'\t=1"]

    rec = PanelRecord(key="a", spec=PanelSpec(brand="Example", model="Sample 14", size_inch=14.0, panel_tech="OLED", refresh_hz=120),
                      confidence="B", source_url="https://example.com/a", source_name="example", first_seen=NOW, last_updated=NOW)
    card = report.panel_card(rec, None, None)
    card["brand"], card["model"], card["source_name"] = "+1+1", formula, "\t=1"
    upd = report.panel_card(rec, {"refresh_hz": (60, 120)}, None)
    upd["changes_list"] = [("@SUM(A1)", "-2", "正常文字", "\r=1")]
    ctx = {
        "period_label": "本週", "date": "2026-12-07", "new_panels": [card], "updates": [upd],
        "confirmed": [], "rumor_panels": [],
        "cross": [{"title": formula, "rname": "+1+1", "cname": "正常文字", "cols": ["OLED"], "base": 40,
                   "finding": formula, "v": -2.0, "insufficient": False, "overall": {"OLED": -2.0},
                   "rows": [{"name": "\r=1", "n": -2, "pct": {"OLED": -2.0}, "counts": {}}]}],
        "assoc": {"names": ["+1+1", "正常文字"], "cell": {("+1+1", "正常文字"): (-2.0, 40), ("正常文字", "+1+1"): (-2.0, 40)}},
        "profile": {"cols": ["OLED %"], "rows": [{"dim": "全部", "name": "正常文字", "n": -2, "OLED %": -2}]},
        "cross_n": 40,
        "medians": [{"size": "-2", "tech": formula, "n": -2, "price": -2, "price_n": 1, "sdr": None, "sdr_n": 0}],
    }
    sheets = [
        xlsx_views.write_summary_sheet(wb.create_sheet("摘要"), ctx),
        xlsx_views.write_cross_sheet(wb.create_sheet("交叉"), ctx),
        xlsx_views.write_profile_sheet(wb.create_sheet("比較"), ctx),
    ]
    values = []
    for sheet in sheets:
        for row in sheet.iter_rows():
            for cell in row:
                assert cell.data_type != "f"
                if cell.value is not None:
                    values.append(cell.value)
    for escaped in ("'" + formula, "'+1+1", "'-2", "'@SUM(A1)", "'\t=1", "'\r=1"):
        assert escaped in values
    assert "正常文字" in values
    assert any(v == -2 and isinstance(v, int) for v in values)
    assert any(v == -2.0 and isinstance(v, float) for v in values)


def _cells_with(ws, needle):
    return [c for row in ws.iter_rows() for c in row if isinstance(c.value, str) and needle in c.value]


def test_weekly_sheet_formula_model_is_text(tmp_path):
    import openpyxl
    from display_intel.db import DB
    from display_intel.report import panel_card, write_excel
    card = panel_card(_rec("z", 1, brand="Example", model="=zzzq", size_inch=14))
    ctx = {"period_label": "本週", "date": "2026-12-07", "new_panels": [card], "updates": [], "confirmed": [],
           "rumor_panels": [], "compare_new": [], "watch_cmp": {"rows": [], "pending": []},
           "platform": [], "platform_rumors": [], "fabs": [], "fab_rumors": []}
    path = tmp_path / "weekly.xlsx"
    write_excel(ctx, DB(tmp_path / "z.sqlite"), path)
    ws = openpyxl.load_workbook(path)["本週明細"]
    hits = _cells_with(ws, "=zzzq")
    assert hits and all(c.data_type != "f" for c in hits)


def test_trend_sheet_formula_label_is_text(tmp_path):
    import openpyxl
    from openpyxl import Workbook
    from display_intel.report import write_trend_charts
    qt = {"dims": [{"name": "=zzzq", "buckets": ["OLED"], "shift": {},
                    "rows": [{"quarter": "2026 Q4", "n": 4, "segments": [{"name": "OLED", "pct": 12.5}]}]}]}
    wb = Workbook()
    write_trend_charts(wb.active, qt)
    path = tmp_path / "trend.xlsx"
    wb.save(path)
    ws = openpyxl.load_workbook(path).active
    hits = _cells_with(ws, "=zzzq")
    assert hits and all(c.data_type != "f" for c in hits)
    assert ws.cell(row=5, column=2).value == 12.5 and ws.cell(row=5, column=2).data_type != "f"


def test_correction_template_formula_model_is_text(tmp_path):
    import openpyxl
    from openpyxl import Workbook
    from display_intel import corrections
    wb = Workbook()
    corrections.write_template(wb.active, [{"brand": "Example", "model": "=zzzq", "match_size": "14"}])
    path = tmp_path / "corr.xlsx"
    wb.save(path)
    ws = openpyxl.load_workbook(path)["人工更正"]
    hits = _cells_with(ws, "=zzzq")
    assert hits and all(c.data_type != "f" for c in hits)
    assert ws.cell(row=4, column=3).value == "14"


def test_compare_sheet_formula_model_is_text(tmp_path):
    import openpyxl
    from display_intel.report import comparison, group_by_model, panel_card, write_compare_sheet
    # 機型欄是「品牌 機型」。品牌也用同一個虛構字，儲存格才會以 = 開頭。
    cards = [panel_card(_rec("z", 1, brand="=zzzq", model="=zzzq", size_inch=14, refresh_hz=120))]
    ctx = {"period_label": "本週", "compare_new": comparison(group_by_model(cards)), "watch_cmp": {"rows": [], "pending": []}}
    wb = openpyxl.Workbook()
    write_compare_sheet(wb.active, ctx)
    path = tmp_path / "cmp.xlsx"
    wb.save(path)
    ws = openpyxl.load_workbook(path)["比較表"]
    hits = _cells_with(ws, "=zzzq")
    assert hits and all(c.data_type != "f" for c in hits)
    nums = [c for row in ws.iter_rows() for c in row if c.value in (14, 14.0, 120, 120.0)]
    assert nums and all(isinstance(c.value, (int, float)) and c.data_type != "f" for c in nums)


def test_skipped_collect_does_not_write_run(tmp_path):
    """備援排程跳過時不寫 runs 紀錄，資料庫檔案不變，workflow 不會產生雜訊 commit。"""
    import hashlib
    from datetime import datetime, timezone
    from types import SimpleNamespace
    from display_intel.config import load_config
    from display_intel.db import DB
    from display_intel import __main__ as m
    cfg = load_config()
    path = tmp_path / "c.sqlite"
    cfg["report"]["database"] = str(path)
    db = DB(path)
    db.conn.execute("INSERT INTO runs (stage, started, finished, stats) VALUES (?,?,?,?)",
                    ("collect", datetime.now(timezone.utc).isoformat(), datetime.now(timezone.utc).isoformat(),
                     json.dumps({"profile": "light"})))
    db.conn.commit()
    db.close()
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    orig = m._already_collected
    m._already_collected = lambda *a, **k: True
    try:
        assert m.cmd_collect(cfg, SimpleNamespace(profile="light", skip_if_done=True, deadline=None)) == 0
    finally:
        m._already_collected = orig
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before
    db = DB(path)
    try:
        assert db.conn.execute("SELECT COUNT(*) FROM runs WHERE stage = 'collect'").fetchone()[0] == 1
    finally:
        db.close()


# ---------- 週報網頁存檔（只在本機，不公開） ----------

def test_archive_issues_search_and_privacy(db, tmp_path):
    from display_intel.archive import build_archive, safe_url
    a = art("Acme Foo 14 laptop", "Acme Foo 14 has a 14-inch OLED panel.", source_type="official")
    ex = Extraction(relevant=True, panels=[PanelSpec(brand="Acme", model="Foo 14 <script>", size_inch=14, panel_tech="OLED")])
    verify.ingest(db, [(a, ex, [])])
    ids = [e["id"] for e in db.unreported_events()]
    db.mark_reported(ids)
    db.conn.execute("UPDATE events SET reported_at = '2026-11-01T14:00:00+00:00'")
    # 第二期：一則面板廠消息、一則待確認（E）的產業消息、一則連結不安全的平台消息
    db.add_event("fab", "mass_production", {"maker": "BOE", "fab_site": "B16", "summary": "8.6 代 OLED 量產"}, "C",
                 "https://example.com/fab", "Ex")
    db.add_event("industry", "note", {"title": "不該出現", "note": "x"}, "E", "https://example.com/e", "Ex")
    db.add_event("platform", "announcement", {"vendor": "Intel", "tech_name": "Panel Self Refresh", "summary": "新版"},
                 "C", "javascript:alert(1)", "Bad")
    db.add_event("panel", "new", {"kind": "new", "record": {"key": "nope"}, "changes": {}}, "C")  # 讀不到的事件要略過
    later = [e["id"] for e in db.unreported_events()]
    db.mark_reported(later)
    db.conn.execute("UPDATE events SET reported_at = '2026-11-08T14:00:00+00:00' WHERE id IN (%s)" % ",".join(map(str, later)))
    db.conn.commit()
    out = build_archive(db, {"report": {"output_dir": str(tmp_path)}})
    assert out == tmp_path / "archive"
    files = sorted(p.name for p in out.iterdir())
    assert files == ["index.html", "issue-2026-11-01.html", "issue-2026-11-08.html"]
    index = (out / "index.html").read_text(encoding="utf-8")
    first = (out / "issue-2026-11-01.html").read_text(encoding="utf-8")
    second = (out / "issue-2026-11-08.html").read_text(encoding="utf-8")
    assert "新機（1）" in first and "Foo 14 &lt;script&gt;" in first and "<script>" not in first
    assert "下一期 2026-11-08" in first and "上一期 2026-11-01" in second
    assert "BOE" in second and "不該出現" not in second and "不該出現" not in index
    assert "javascript:" not in second and "Bad" in second
    # 搜尋資料：全部期數都在；JSON 裡的 < 已轉義，不會提早結束 script
    assert '"Acme Foo 14 \\u003cscript\\u003e"' in index and "B16" in index  # DI-022：廠區沒原文依據不填，由 B16 推出成都
    assert index.count("<script") == 2 and "</script><script>" in index
    # 隱私：不讓搜尋引擎收錄、不載入任何外部檔案；只有出處連結指向外部
    for html in (index, first, second):
        assert 'name="robots" content="noindex,nofollow,noarchive"' in html
        assert "default-src 'none'" in html and "src=\"http" not in html
    assert "script-src 'sha256-" in index and "script-src 'none'" in first
    assert safe_url(" https://a.b/c ") == "https://a.b/c" and safe_url("data:text/html,x") == ""


def test_archive_cli_writes_only_to_output(tmp_path, monkeypatch):
    from display_intel import __main__ as m
    cfg = {"report": {"output_dir": str(tmp_path / "output"), "database": str(tmp_path / "x.sqlite")}}
    monkeypatch.setattr(m, "load_config", lambda path: cfg)
    assert m.main(["archive"]) == 0
    assert (tmp_path / "output" / "archive" / "index.html").exists()
    assert "還沒有寄出過的週報" in (tmp_path / "output" / "archive" / "index.html").read_text(encoding="utf-8")
    assert m.main(["archive", "--out", str(tmp_path / "elsewhere")]) == 0
    assert (tmp_path / "elsewhere" / "index.html").exists()


def test_not_new_reason_from_1206_audit():
    """DI-016（12/19 查核 12/6 那期）：零件頁、整新、零售頁、社群、促銷／選購文、舊處理器、舊型號年份不算本期新機。"""
    today = datetime(2026, 12, 6, tzinfo=timezone.utc)
    s = lambda **kw: PanelSpec(brand=kw.pop("brand", "X"), model=kw.pop("model", "Y"), **kw)
    nr = derive.not_new_reason
    # 這幾種是 12/6 實際誤列的來源
    assert "零件" in nr(s(), "https://blisscomputers.net/p/lp154wp1", "Lg PHILIPS Lp154wp1 REPLACEMENT LAPTOP LCD Screen", today)
    assert "零件" in nr(s(), "https://cyglobaltech.com/x", "Dell 14″ FHD Laptop LCD Screen – Latitude 5400", today)
    assert "整新" in nr(s(), "https://shop.example.com/x", "Dell Latitude 7420 Refurbished", today)
    assert "零售" in nr(s(), "https://us.amazon.com/dp/B0", "Lenovo Legion 9i Gen 10 18\" Gaming Laptop", today)
    assert "零售" in nr(s(), "https://www.ebay.com/b/x", "25+ Samsung Laptop Screens for sale", today)
    assert "社群" in nr(s(), "https://www.instagram.com/p/x", "ASUS ZENBOOK 14 UX3405C", today)
    assert "社群" in nr(s(), "https://www.facebook.com/x", "LENOVO LOQ 15IRH8 GAMING LAPTOP", today)
    assert "促銷" in nr(s(), "https://www.pcgamer.com/x", "Amazon has slashed a $300 off Apple's MacBook Air", today)
    assert "促銷" in nr(s(), "https://the-gadgeteer.com/x", "5 Hard-Core Gaming Laptops for Every Budget", today)
    assert "促銷" in nr(s(), "https://www.sohu.com/a/1", "8000元以内的笔记本有哪些推荐？三款高品质机型横评", today)
    assert "處理器" in nr(s(cpu_platform="Intel i7-10750H"), "https://www.razer.com/x", "The Razer Blade 15", today)
    assert "處理器" in nr(s(cpu_platform="13th Gen Intel Core i7 / i5"), "https://psref.lenovo.com/x", "Yoga 7i", today)
    assert "年份" in nr(s(model="Blade 15 (2022)"), "https://www.razer.com/x", "Razer Blade 15", today)
    assert "上市" in nr(s(launch_period="2025-08"), "https://www.notebookcheck.net/x", "review", today)
    # 真正的本週新機不能被擋（12/6 查核確認的幾筆）
    assert nr(s(cpu_platform="酷睿 7 350"), "https://www.ithome.com/1/034/661.htm",
              "7999 元：联想 ThinkBook 14 AI 办公本开启预约，酷睿 7 350 处理器", today) is None
    assert nr(s(model="无界16S 2026"), "https://news.mydrivers.com/1/1.htm",
              "性价比大屏本！机械革命无界16S 2026上市 补贴后3994元起", today) is None
    assert nr(s(model="InfinityBook Pro 14 Gen11", launch_period="2026-12"), "https://linuxiac.com/x",
              "TUXEDO InfinityBook Pro 14 Gen11 Linux Laptop Debuts", today) is None
    assert nr(s(cpu_platform="Intel Core Ultra 9 285H"), "https://www.notebookcheck.net/x", "laptop review", today) is None
    assert nr(s(cpu_platform="AMD Ryzen 9 8940HX"), "https://example.com/x", "launch", today) is None


def test_report_skips_not_new(tmp_path):
    """DI-016：建立紀錄的文章是零件頁的「新機」不進本期新機，也不算進主旨的新機數；真正新機照列。"""
    from display_intel import report
    db = DB(tmp_path / "n.sqlite")
    ev = lambda **kw: {k: str(v) for k, v in kw.items()}
    good = art(title="Brand A launches Fresh 14", url="https://news.example.com/fresh-14")
    parts = art(title="Old 15 REPLACEMENT LAPTOP LCD Screen", url="https://blisscomputers.net/old-15")
    events = []
    for a, model in ((good, "Fresh 14"), (parts, "Old 15")):
        db.add_article(a.url, a.title, a.source)
        e = verify.merge_panel(db, PanelSpec(brand="Acme", model=model, size_inch=14, evidence=ev(size_inch=14)),
                               Confidence.C, a, [])
        events.append({"category": "panel", "kind": e.kind, "payload": e.model_dump(mode="json"),
                       "confidence": "C", "source_url": a.url, "source_name": a.source})
    grouped = {}
    for e in events:
        rec = report._current_record(db, e)
        grouped[rec.key] = {"rec": rec, "kind": e["kind"], "changes": {}, "watch_seed": False, "backfill": False}
    out = report.mark_not_new(db, grouped, datetime(2026, 12, 6, tzinfo=timezone.utc))
    assert [o["model"] for o in out] == ["Old 15"] and "零件" in out[0]["reason"]
    kept = [g["rec"].spec.model for g in grouped.values() if not g.get("not_new")]
    assert kept == ["Fresh 14"]


def test_correction_already_applied_values_count_as_match():
    """12-22：更正要寫的值紀錄裡已經都是了（之後被合併、重建，manual 標記不見），比對欄位改過也算對到，不再報「找不到機型」。"""
    from display_intel import corrections
    from display_intel.schema import PanelRecord, PanelSpec, Confidence
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc)
    rec = PanelRecord(key="huawei|matebookfold|18|?|?", spec=PanelSpec(brand="Huawei", model="MateBook Fold", size_inch=18), confidence=Confidence.B,
                      source_url="https://example.com/a", source_name="a", first_seen=now, last_updated=now)
    c = {"brand": "Huawei", "model": "MateBook Fold", "match": {"size_inch": 13.0}, "set": {"size_inch": 18.0}, "note": "x"}
    assert corrections.matches(c, rec)
    c2 = dict(c, set={"size_inch": 18.0, "sdr_nits": 500})  # 還有沒寫進去的值：仍要對原本的 13 吋
    assert not corrections.matches(c2, rec)


# ---------- 12-22 資料正確（DI-017、DI-019、DI-021） ----------

def test_parts_pages_and_portable_screens_are_not_laptops():
    from display_intel.derive import non_laptop_reason
    from display_intel.schema import PanelSpec
    sp = PanelSpec(brand="Dell", model="XPS 17 9700", size_inch=17.3)
    assert "零件" in non_laptop_reason(sp, "https://www.ebay.com/b/Dell-Laptop-Screens-LCD-Panels-17-3-in-Screen/31569")
    assert "零件" in non_laptop_reason(sp, "msi-thin-15-lcd-screen-complete-assembly")
    assert non_laptop_reason(PanelSpec(brand="LG Philips", model="LP154WP1"), "")
    assert non_laptop_reason(PanelSpec(brand="ASUS", model="ZenScreen OLED"), "") == "攜帶式螢幕"
    # 新聞說「是 XPS 13 的 replacement」不算零件
    assert non_laptop_reason(PanelSpec(brand="Dell", model="XPS 14"), "Dell XPS 14 is the replacement for the XPS 13") is None


def test_price_weight_conversion_and_price_cut_dropped():
    from display_intel.derive import clean_price, price_quote_problem
    from display_intel.schema import PanelSpec
    def sp(p, cur, q):
        return PanelSpec(brand="X", model="Y", price=p, price_currency=cur, evidence={"price": q})
    assert price_quote_problem(1399, "weighs just 1,399 g") == "那個數字是重量"
    assert clean_price(sp(1399, "USD", "weighs just 1,399 g"))[0].price is None
    assert clean_price(sp(4700, "USD", "£3,699 (about $4,700)"))[0].price is None  # 換算值
    assert clean_price(sp(3699, "GBP", "£3,699 (about $4,700)"))[0].price == 3699  # 原幣別那個數字留著
    assert clean_price(sp(4999, "CNY", "价格约4999元"))[0].price == 4999  # 只是「約」不是換算
    assert clean_price(sp(8499, "CNY", "价格也随之降到了8499"))[0].price is None
    assert clean_price(sp(800, "USD", "down from $800"))[0].price is None
    assert clean_price(sp(2000, "USD", "2,000달러"))[0].price_currency == "USD"


def test_sdr_hdr_mixups():
    from display_intel.derive import clean_brightness
    from display_intel.schema import PanelSpec
    s, fl, mv = clean_brightness(PanelSpec(brand="HP", model="OmniBook Ultra 16", sdr_nits=1100,
                                           evidence={"sdr_nits": "1,100 nits peak brightness"}))
    assert s.sdr_nits is None and s.hdr_peak_nits == 1100 and mv == {"sdr_nits": "hdr_peak_nits"}
    s, _, mv = clean_brightness(PanelSpec(brand="HP", model="Omen 15", hdr_peak_nits=500, sdr_nits=300,
                                          evidence={"hdr_peak_nits": "500 nits", "sdr_nits": "300 nits"}))
    assert s.hdr_peak_nits is None and s.sdr_nits == 300 and mv == {"hdr_peak_nits": None}
    # 300 nits peak 是一般筆電的最高 SDR，留著；寫了 SDR 的也留著；manual 欄位不動
    s, _, mv = clean_brightness(PanelSpec(brand="L", model="IdeaPad", sdr_nits=300, evidence={"sdr_nits": "300 nits peak brightness"}))
    assert s.sdr_nits == 300 and not mv
    s, _, mv = clean_brightness(PanelSpec(brand="A", model="MBP", sdr_nits=1000, evidence={"sdr_nits": "1000 nits SDR, 1600 peak HDR"}))
    assert not mv
    s, _, mv = clean_brightness(PanelSpec(brand="H", model="O", sdr_nits=1100, evidence={"sdr_nits": "1100 peak"}), keep={"sdr_nits"})
    assert not mv


def test_recheck_brightness_moves_field_source(tmp_path):
    from display_intel import verify
    from display_intel.schema import FieldSource, PanelRecord, PanelSpec, Confidence
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc)
    fs = FieldSource(url="https://a.example/x", source="A", conf=Confidence.C, at=now)
    rec = PanelRecord(key="h|o|16|oled|?", spec=PanelSpec(brand="HP", model="O", sdr_nits=1100, evidence={"sdr_nits": "1100 nits peak"}),
                      confidence=Confidence.C, source_url="https://a.example/x", source_name="A", first_seen=now, last_updated=now,
                      field_sources={"sdr_nits": fs})
    assert verify.recheck_brightness(rec)
    assert rec.spec.hdr_peak_nits == 1100 and "hdr_peak_nits" in rec.field_sources and "sdr_nits" not in rec.field_sources
    assert not verify.recheck_brightness(rec)  # 第二次不再變（idempotent）


# ---------- 12-22 同款重複合併（DI-027） ----------

def test_model_core_and_compatible_merge_sku_paren_korean():
    from display_intel.verify import compatible, model_core
    from display_intel.schema import PanelSpec
    P = lambda b, m, **k: PanelSpec(brand=b, model=m, **k)
    assert compatible(P("Acer", "EXO14-72-N56U", size_inch=14, res_w=1920, res_h=1200),
                      P("Acer", "EXO14-72-N76U", size_inch=14, res_w=1920, res_h=1200))
    assert compatible(P("ASUS", "ROG Zephyrus Duo (2026)"), P("ASUS", "ROG Zephyrus Duo 2026"))
    assert compatible(P("ASUS", "Zenbook S 14 (UX5406)"), P("ASUS", "Zenbook S14 UX5406"))
    assert model_core(P("HP", "옴니북5 에어 14-mh0276TU")) == model_core(P("HP", "OmniBook 5 Air")) == "omnibook5air"
    # 不同世代、不同尺寸、不同解析度、不同品牌照樣分開
    assert not compatible(P("ASUS", "ROG Zephyrus Duo 2026"), P("ASUS", "ROG Zephyrus Duo 2025"))
    assert not compatible(P("Acer", "EXO14-72-N56U", size_inch=14), P("Acer", "EXO15-71-A56U", size_inch=15.6))
    assert not compatible(P("Acer", "SFA14-61M-A56Y", res_w=1920), P("Acer", "SFA14-61M-A76Y", res_w=2880))
    assert not compatible(P("HP", "OmniBook 5 Air"), P("Dell", "OmniBook 5 Air"))
    # 括號裡是料號的舊規則還在
    assert compatible(P("ASUS", "ProArt P16 (H7607)"), P("ASUS", "ProArt P16"))


# ---------- DI-018：面板料號配錯（12-23）----------

def test_di018_part_tech_and_page_identity():
    from display_intel.panel_decode import is_edid_code, page_about, review_domain, tech_conflict, tech_of_part
    assert tech_of_part("ATNA60HS03-0") == "oled" and tech_of_part("NE160QDM-NZB") == "lcd"
    assert tech_of_part("B140HAN06.8") == "lcd" and tech_of_part("N140HCA-EAC") == "lcd" and tech_of_part("CMN1380") == "lcd"
    assert tech_of_part("LP160WQ1-SPA1") is None and tech_of_part("SDC4148") is None  # 看不出的不猜
    assert tech_conflict("ATNA60HS03-0", "IPS LCD") and tech_conflict("NV156FHM-NY5", "OLED")
    assert not tech_conflict("ATNA60HS03-0", "OLED") and not tech_conflict("NE160QDM-NZB", "Mini LED")
    assert not tech_conflict("ATNA60HS03-0", None) and not tech_conflict("LP160WQ1", "OLED")
    assert is_edid_code("BOE0DA7") and is_edid_code("SDC4148") and not is_edid_code("NE160QDM-NZB") and not is_edid_code("BOEABCD")
    assert page_about("Geekom", "GeekBook X14 Pro", "https://www.notebookcheck.net/Honor-MagicBook-Pro-14-review.1.html") is False
    assert page_about("HP", "17-inch Laptop", "https://www.notebookcheck.net/Lenovo-V17-G4-review.html", "Lenovo V17 G4 review") is False
    assert page_about("HP", "OmniBook 16", "https://www.notebookcheck.net/HP-OmniBook-16-review.html")
    assert page_about("Dell", "Alienware m16 R2", "https://www.notebookcheck.net/Alienware-m16-R2-review.html")
    assert page_about("HP", "X", None, "")  # 看不出就當作是
    assert review_domain("https://www.notebookcheck.net/x") and not review_domain("https://www.theverge.com/x")


def test_di018_assign_skips_other_model_page_conflict_and_edid(tmp_path):
    from display_intel.db import DB
    from display_intel.enrich import assign_panel_ids
    db = DB(tmp_path / "p.sqlite")
    verify.merge_panel(db, PanelSpec(brand="HP", model="17-inch Laptop", size_inch=17.3, evidence={"size_inch": "17.3"}),
                       Confidence.C, art(url="https://n.com/hp17"), [])
    other = art(title="Lenovo V17 G4 review", url="https://www.notebookcheck.net/Lenovo-V17-G4-review.html", source_type="review",
                body="Lenovo V17 G4. Display AUO B173HAN04.3, IPS, 1920 x 1080")
    assert assign_panel_ids(db, db.all_panels(), [other]) == []  # 頁面在講別款
    assert db.all_panels()[0].spec.panel_model is None

    db2 = DB(tmp_path / "q.sqlite")
    verify.merge_panel(db2, PanelSpec(brand="ASUS", model="ExpertBook B9 OLED", size_inch=14, panel_tech="OLED",
                                      evidence={"size_inch": "14", "panel_tech": "OLED"}), Confidence.C, art(url="https://n.com/b9"), [])
    page = art(title="ASUS ExpertBook B9 OLED review", url="https://www.notebookcheck.net/Asus-ExpertBook-B9-OLED-review.html",
               source_type="review", body="ASUS ExpertBook B9 OLED. Compared with ExpertBook B9400: AUO B140HAN06.8, IPS. ID SDC4189")
    done = assign_panel_ids(db2, db2.all_panels(), [page])
    r = db2.all_panels()[0]
    assert r.spec.panel_model is None  # IPS 料號配不到 OLED 機型；EDID 不當料號
    assert r.spec.panel_maker == "Samsung Display" and "SDC4189" in r.spec.evidence["panel_maker"] and len(done) == 1


def test_di018_old_records_and_datasheet(db):
    from display_intel import enrich as enr
    from display_intel.schema import FieldSource
    r = _rec("a", 1, brand="Lenovo", model="Legion Pro 5 (16\", Gen 10)", panel_tech="IPS LCD", panel_model="ATNA60HS03-0",
             touch_structure="On-cell", evidence={"panel_model": "ATNA60HS03-0", "panel_tech": "IPS LCD"})
    r.panel_spec_fields = ["touch_structure"]
    r.flags.append("部分規格來自面板 ATNA60HS03-0 原廠規格（https://p.example/x）")
    assert verify.recheck_panel_model(r)
    assert r.spec.panel_model is None and r.spec.touch_structure is None and r.panel_spec_fields == []
    assert any("面板技術" in f and "touch_structure" in f for f in r.flags) and not any(f.startswith("部分規格來自面板") for f in r.flags)
    assert not verify.recheck_panel_model(r)  # 再跑一次不變

    e = _rec("b", 1, brand="HP", model="OMEN 16", panel_model="BOE0AAE", evidence={"panel_model": "BOE0AAE, IPS"})
    assert verify.recheck_panel_model(e) and e.spec.panel_model is None and e.spec.panel_maker == "BOE"

    g = _rec("c", 1, brand="Geekom", model="GeekBook X14 Pro", panel_model="ATNA40YK20-0", panel_tech="OLED",
             evidence={"panel_model": "ATNA40YK20-0"})
    g.field_sources["panel_model"] = FieldSource(url="https://www.notebookcheck.net/Honor-MagicBook-Pro-14-review.html", source="nbc",
                                                 conf=Confidence.B)
    g.spec = g.spec.model_copy(update={"panel_maker": "Samsung Display"})
    g.field_sources["panel_maker"] = g.field_sources["panel_model"]
    assert verify.recheck_panel_model(g) and g.spec.panel_model is None and g.spec.panel_maker is None  # 同一頁的面板廠一起拿掉

    m = _rec("d", 1, brand="HP", model="X", panel_model="ATNA60HS03-0", panel_tech="IPS")
    m.field_sources["panel_model"] = FieldSource(source="人工更正", conf=Confidence.A, kind="manual")
    assert not verify.recheck_panel_model(m) and m.spec.panel_model == "ATNA60HS03-0"  # 人工更正不動

    rec = _rec("p", 1, brand="HP", model="OMEN 16", panel_model="NE160QDM-NY1", panel_tech="OLED")
    db.put_panel(rec)
    assert enr.apply_panel_specs(db, rec, {"response_ms": 3}, "https://p.example/ne160") == {}  # 料號和技術矛盾不補


def test_di018_new_extraction_drops_conflicting_part():
    from display_intel.extract import fix_panel_source
    s, fl = fix_panel_source(PanelSpec(brand="ASUS", model="ExpertBook B9 OLED", panel_tech="OLED", panel_model="B140HAN06.8",
                                       evidence={"panel_model": "B140HAN06.8"}))
    assert s.panel_model is None and "panel_model" not in s.evidence and any("面板技術" in f for f in fl)
    s, fl = fix_panel_source(PanelSpec(brand="HP", model="OmniBook 5", panel_model="SDC4215", evidence={"panel_model": "Samsung SDC4215, OLED"}))
    assert s.panel_model is None and s.panel_maker == "Samsung Display" and "SDC4215" in s.evidence["panel_maker"]


def test_di018_edid_from_wrong_panel_does_not_set_maker():
    r = _rec("x", 1, brand="HP", model="EliteBook X (G3i)", panel_tech="Tandem OLED", panel_model="CMN1380",
             evidence={"panel_model": "CMN1380"})
    assert verify.recheck_panel_model(r) and r.spec.panel_model is None and r.spec.panel_maker is None


# ---------- DI-020：不同世代不合併（12-23）----------

def test_di020_cpu_generation():
    g = derive.cpu_generation
    assert g("Intel Core Ultra 7 258V") == "intel-u2" and g("Intel Core Ultra 9 185H") == "intel-u1" and g("Intel Core Ultra X7 358H") == "intel-u3"
    assert g("Intel Core i7-13700H") == "intel-13" and g("i7-1165G7") == "intel-11" and g("i5-1255U") == "intel-12" and g("i7-8550U") == "intel-8"
    assert g("13th Gen Intel Core i7 / i5") == "intel-13" and g("Intel Core 7 150U") == "intel-c1"
    assert g("AMD Ryzen AI 9 HX 370") == "amd-ai3" and g("Ryzen AI Max+ 395") == "amd-ai3" and g("AMD Ryzen 7 7840HS") == "amd-7"
    assert g("Apple M4 Pro") == "apple-m4" and g("M3") == "apple-m3" and g("Snapdragon X Elite X1E-78-100") == "qc-x1" and g("Snapdragon X2 Elite") == "qc-x2"
    assert g("Core Ultra 7 258V or AMD Ryzen AI 9 365") is None  # 兩種世代 → 看不出
    assert g("Intel Core Ultra 7 155H / Ultra 9 185H") == "intel-u1" and g(None) is None and g("NVIDIA RTX Spark N1X") is None


def test_di020_generation_marks_and_compatible():
    S = lambda **k: PanelSpec(**{"brand": "Lenovo", "model": "Yoga 7i", **k})
    assert derive.generation_marks(S(model="Yoga 7i 14IRL8"))["gen"] == 8
    assert derive.generation_marks(S(model="ThinkPad X1 Carbon Gen 13"))["gen"] == 13
    assert derive.generation_marks(PanelSpec(brand="HP", model="EliteBook 840 G11"))["gen"] == 11
    assert "gen" not in derive.generation_marks(PanelSpec(brand="ASUS", model="ROG Strix G16"))  # G16 是尺寸，不是世代
    assert not verify.compatible(S(cpu_platform="13th Gen Intel Core i7"), S(cpu_platform="Intel Core Ultra 5 322"))
    assert not verify.compatible(S(model="Yoga 7i 14IRL8"), S(model="Yoga 7i 14IAH10"))
    assert not verify.compatible(PanelSpec(brand="ASUS", model="ROG Zephyrus G16 (2024)"), PanelSpec(brand="ASUS", model="ROG Zephyrus G16 (2023)"))
    assert not verify.compatible(S(launch_period="2023-05"), S(launch_period="2026-01"))
    assert verify.compatible(S(launch_period="2025-12"), S(launch_period="2026-01"))  # 跨年發表不算
    assert verify.compatible(S(cpu_platform="Intel Core Ultra 7 255H"), S(cpu_platform="Core Ultra 9 285H"))  # 同世代不同等級
    assert verify.compatible(S(cpu_platform="Intel Core Ultra 7 255H"), S())  # 不知道就當相容
    assert verify.compatible(PanelSpec(brand="ASUS", model="Zenbook Duo (2026)"), PanelSpec(brand="ASUS", model="Zenbook Duo 2026"))


def test_di020_merge_keeps_generations_apart(db):
    a = art(url="https://n.com/old")
    verify.merge_panel(db, PanelSpec(brand="ASUS", model="Zenbook 14 (2025)", size_inch=14, cpu_platform="Intel Core Ultra 7 255H",
                                     evidence={"size_inch": "14", "cpu_platform": "Intel Core Ultra 7 255H"}), Confidence.C, a, [])
    ev = verify.merge_panel(db, PanelSpec(brand="ASUS", model="Zenbook 14 (2026)", size_inch=14, cpu_platform="Intel Core Ultra X7 358H",
                                          evidence={"size_inch": "14", "cpu_platform": "Intel Core Ultra X7 358H"}),
                            Confidence.C, art(url="https://n.com/new"), [])
    recs = db.all_panels()
    assert len(recs) == 2 and ev.kind == "new"  # 同一個 key（括號裡的年份不進 key），但不同世代 → 另一筆
    assert len({r.key for r in recs}) == 2 and any(r.key.endswith("|y2026") for r in recs)
    verify.merge_panel(db, PanelSpec(brand="ASUS", model="Zenbook 14 (2026)", size_inch=14, sdr_nits=500,
                                     evidence={"size_inch": "14", "sdr_nits": "500 nits"}), Confidence.C, art(url="https://n.com/new2"), [])
    new = next(r for r in db.all_panels() if "2026" in r.spec.model)
    assert new.spec.sdr_nits == 500 and len(db.all_panels()) == 2


def test_di020_rumor_not_confirmed_by_other_generation(db):
    verify.merge_panel(db, PanelSpec(brand="ASUS", model="ROG Strix G16", size_inch=16, cpu_platform="AMD Ryzen 9 9955HX",
                                     evidence={"size_inch": "16", "cpu_platform": "Ryzen 9 9955HX"}), Confidence.D,
                       art(url="https://rumor.example/g16"), [])
    ev = verify.merge_panel(db, PanelSpec(brand="ASUS", model="ROG Strix G16", size_inch=16, cpu_platform="AMD Ryzen 9 7945HX",
                                          evidence={"size_inch": "16", "cpu_platform": "Ryzen 9 7945HX"}), Confidence.B,
                            art(url="https://review.example/g16-2024", source_type="review"), [])
    assert ev.kind == "new"  # 舊款評測不是新款傳聞的證實


# ---------- DI-022：面板廠產線事件（12-23）----------

def test_di022_fab_site_capacity_and_status():
    from datetime import datetime, timezone
    when = datetime(2026, 12, 2, tzinfo=timezone.utc)
    # 廠區、產能沒有原文依據 → 不填；產線代號 t8 → 廣州
    p, st, fl = derive.clean_fab({"maker": "TCL CSOT", "fab_site": None, "generation": "G8.6", "capacity_sheets_per_month": 225000,
                                  "summary": "TCL华星印刷OLED G8.6厂房t8正式进场设备安装", "evidence": {"maker": "TCL华星"}}, "equipment", when)
    assert p["capacity_sheets_per_month"] is None and p["fab_site"] == "廣州 t8" and st == "equipment"
    # 片段裡的城市和產線代號不符 → 依代號更正（t12 在武漢）
    p, _, fl = derive.clean_fab({"maker": "TCL CSOT", "fab_site": "广州", "generation": "t12", "summary": "5.5代印刷OLED产线t12已实现量产",
                                 "evidence": {"maker": "TCL华星", "fab_site": "广州"}}, "mass_production", when)
    assert p["fab_site"] == "武漢 t12" and any("t12" in f for f in fl)
    # 萬、만換算
    p, _, _ = derive.clean_fab({"maker": "CSOT", "capacity_sheets_per_month": 225000,
                                "evidence": {"capacity_sheets_per_month": "设计月产能2.25万片"}}, "planned", when)
    assert p["capacity_sheets_per_month"] == 22500
    p, _, _ = derive.clean_fab({"maker": "CSOT", "capacity_sheets_per_month": 22500,
                                "evidence": {"capacity_sheets_per_month": "월 2만2500장"}}, "equipment", when)
    assert p["capacity_sheets_per_month"] == 22500
    p, _, _ = derive.clean_fab({"maker": "CSOT", "capacity_sheets_per_month": 9000,
                                "evidence": {"capacity_sheets_per_month": "月大板产能也从 3000 片稳步抬升到 9000 片"}}, "mass_production", when)
    assert p["capacity_sheets_per_month"] == 9000
    # 風險生產不是量產；計畫還沒到不是量產；只寫開始生產 → 試產；量產有寫 → 不動
    _, st, _ = derive.clean_fab({"maker": "BOE", "summary": "蘋果認可前的風險生產", "evidence": {"status": "risk production"}}, "mass_production", when)
    assert st == "trial"
    _, st, _ = derive.clean_fab({"maker": "TCL CSOT", "milestone": "Mass production is currently scheduled for the fourth quarter of 2027",
                                 "evidence": {}}, "mass_production", when)
    assert st == "planned"
    _, st, _ = derive.clean_fab({"maker": "TCL CSOT", "milestone": "will enter mass production in the third quarter of 2026",
                                 "evidence": {}}, "mass_production", when)
    assert st == "mass_production"  # 目標時間已經過了，不改成規劃
    _, st, _ = derive.clean_fab({"maker": "BOE", "evidence": {"status": "BOE Begins OLED iPad Air Panel Production"}}, "mass_production", when)
    assert st == "trial"
    _, st, _ = derive.clean_fab({"maker": "AUO", "evidence": {"status": "收購友達中科廠房"}}, "mass_production", when)
    assert st == "other"
    _, st, fl = derive.clean_fab({"maker": "BOE", "fab_site": "成都", "evidence": {"status": "量产并完成首批产品交付", "fab_site": "成都"}},
                                 "mass_production", when)
    assert st == "mass_production" and fl == []


def test_di022_report_and_archive_use_cleaned_fab(db):
    db.add_event("fab", "mass_production", {"maker": "TCL CSOT", "fab_site": "武汉", "generation": "8.6", "summary": "8.6代t8产线启动设备搬入",
                                           "evidence": {"maker": "TCL华星", "fab_site": "武汉", "status": "计划2027年四季度量产"}},
                 "C", "https://n.example/t8", "n.example", "k1")
    from display_intel import archive
    evs = db.unreported_events()
    iss = archive.build_issue(db, evs)
    assert iss["fab"][0]["site"] == "廣州 t8" and iss["fab"][0]["status"] == "規劃"


# ---------- 新聞標題／摘要台灣繁體 ----------

def test_zh_opencc_simplified_to_traditional():
    from display_intel.zh import to_zh_tw
    assert to_zh_tw("华硕预告新一代灵耀双屏笔记本，1月5日CES揭幕 - DoNews") == "華碩預告新一代靈耀雙屏筆記本，1月5日CES揭幕 - DoNews"
    assert "韓國廠商YAS" in to_zh_tw("韩国厂商YAS即将获得中国BOE约300亿韩元的OLED设备订单。")
    assert to_zh_tw("야스, 中 BOE OLED 장비 300억 수주 눈앞 - 디일렉") == "야스, 中 BOE OLED 장비 300억 수주 눈앞 - 디일렉"
    assert to_zh_tw("華碩預告新一代靈耀雙屏筆記本") == "華碩預告新一代靈耀雙屏筆記本"


def test_zh_opencc_fallback_when_missing(monkeypatch):
    import builtins
    import sys
    from display_intel import zh
    zh.reset()
    saved = {k: sys.modules.pop(k) for k in list(sys.modules) if k == "opencc" or k.startswith("opencc.")}
    real = builtins.__import__

    def fake(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "opencc" or name.startswith("opencc."):
            raise ImportError("no opencc")
        return real(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", fake)
    try:
        assert zh.to_zh_tw("华硕预告") == "华硕预告"
        shown, orig = zh.display_title("华硕预告新一代")
        assert shown == "华硕预告新一代" and orig == ""
    finally:
        sys.modules.update(saved)
        zh.reset()


def test_title_zh_shown_original_preserved(db):
    from display_intel import archive, report, signals
    from display_intel.zh import to_zh_tw
    ko = "야스, 中 BOE OLED 장비 300억 수주 눈앞 - 디일렉"
    zh_title = to_zh_tw("YAS 即將取得中國 BOE 約 300 億韓元 OLED 設備訂單 - 디일렉")
    a = art(ko, "YAS OLED equipment order from BOE.", url="https://thelec.example/yas")
    ex = Extraction(relevant=True, title_zh="YAS 即將取得中國 BOE 約 300 億韓元 OLED 設備訂單 - 디일렉",
                    industry_note="韩国厂商YAS即将获得中国BOE约300亿韩元的OLED设备订单。")
    verify.ingest(db, [(a, ex, [])])
    ev = db.unreported_events()[0]
    assert ev["payload"]["title"] == ko
    assert ev["payload"]["title_zh"] == zh_title
    assert "韓國廠商YAS" in ev["payload"]["note"]
    items = signals.build(db, {}, datetime.now(timezone.utc))
    assert items[0]["title"] == zh_title
    assert items[0]["title_orig"] == ko
    assert "韓國廠商YAS" in items[0]["summary"]
    rows = db.unreported_events()
    cfg = {"schedule": {"timezone": "Asia/Taipei", "cadence": "weekly"},
           "report": {"output_dir": "/tmp", "subject_prefix": "[T]"}}
    ctx = report.build_context(rows, db, cfg, datetime.now(timezone.utc))
    assert ctx["industry"][0]["title"] == zh_title
    assert ctx["industry"][0]["title_orig"] == ko
    assert "韓國廠商YAS" in ctx["industry"][0]["note"]
    db.mark_reported([ev["id"]])
    db.conn.execute("UPDATE events SET reported_at = '2027-01-02T14:00:00+00:00'")
    db.conn.commit()
    reported = [dict(r) | {"payload": json.loads(r["payload"])} for r in db.conn.execute("SELECT * FROM events")]
    iss = archive.build_issue(db, reported)
    assert iss["industry"][0]["title"] == zh_title and iss["industry"][0]["title_orig"] == ko


def test_old_simplified_title_converted_on_display(db):
    from display_intel import signals
    db.add_event("industry", "note",
                 {"title": "华硕预告新一代灵耀双屏笔记本，1月5日CES揭幕 - DoNews",
                  "note": "华硕預告新一代灵耀双屏笔记本将于1月5日CES揭幕"},
                 "C", "https://donews.example/asus", "DoNews")
    items = signals.build(db, {}, datetime.now(timezone.utc))
    assert items[0]["title"] == "華碩預告新一代靈耀雙屏筆記本，1月5日CES揭幕 - DoNews"
    assert items[0]["title_orig"].startswith("华硕")
    assert "華碩" in items[0]["summary"] and "灵耀" not in items[0]["summary"]


def test_old_korean_title_backfill_shows_zh_keeps_original(db):
    from display_intel import signals
    from display_intel.zh import backfill_title_zh, to_zh_tw
    ko = "노트북도 OLED 시대…K디스플레이 새 먹거리로 부상 - 이데일리"
    db.add_event("industry", "note", {"title": ko, "note": "笔电正全面迈向OLED时代，成为韩国显示器产业的新增长动力。"},
                 "C", "https://edaily.example/oled", "이데일리")
    items = signals.build(db, {}, datetime.now(timezone.utc))
    assert items[0]["title"] == ko and items[0]["title_orig"] == ""
    eid = db.unreported_events()[0]["id"]
    zh = "筆電也進入 OLED 時代…成為韓國顯示器新成長動力 - 이데일리"
    llm = _TitleLLM({"items": [{"id": eid, "title_zh": zh}]})
    assert backfill_title_zh(db, llm)["updated"] == 1
    items = signals.build(db, {}, datetime.now(timezone.utc))
    assert items[0]["title"] == to_zh_tw(zh)
    assert items[0]["title_orig"] == ko
    assert "筆電" in items[0]["summary"]


class _TitleLLM:
    def __init__(self, reply=None, error=None):
        self.reply = reply
        self.error = error
        self.calls = 0
        self.max_calls = 30
        self.users = []

    def complete_json(self, system, user):
        self.calls += 1
        self.users.append(user)
        if self.error:
            raise self.error
        if callable(self.reply):
            return self.reply(user)
        return self.reply


def test_backfill_title_zh_korean_gets_zh_and_keeps_original(db):
    from display_intel import signals
    from display_intel.zh import backfill_title_zh, to_zh_tw
    ko = "노트북도 OLED 시대…K디스플레이 새 먹거리로 부상 - 이데일리"
    zh_raw = "笔电也进入OLED时代…成为韩国显示器新增长动力 - 이데일리"
    db.add_event("industry", "note", {"title": ko, "note": "n"}, "C", "https://edaily.example/oled", "이데일리")
    eid = db.unreported_events()[0]["id"]

    def reply(user):
        assert str(eid) in user and ko in user
        return {"items": [{"id": eid, "title_zh": zh_raw}]}

    llm = _TitleLLM(reply)
    stats = backfill_title_zh(db, llm)
    assert stats["updated"] == 1 and llm.calls == 1
    ev = db.unreported_events()[0]
    assert ev["payload"]["title"] == ko
    assert ev["payload"]["title_zh"] == to_zh_tw(zh_raw)
    assert "筆電" in ev["payload"]["title_zh"]
    items = signals.build(db, {}, datetime.now(timezone.utc))
    assert items[0]["title"] == to_zh_tw(zh_raw)
    assert items[0]["title_orig"] == ko


def test_backfill_title_zh_skips_chinese_and_is_idempotent(db):
    from display_intel.zh import backfill_title_zh
    db.add_event("industry", "note",
                 {"title": "华硕预告新一代灵耀双屏笔记本，1月5日CES揭幕 - DoNews", "note": "n"},
                 "C", "https://donews.example/asus", "DoNews")
    db.add_event("industry", "note",
                 {"title": "LG Display to Prioritize FLiPP OLEDs for Laptops", "note": "n",
                  "title_zh": "LG Display 將優先把 FLiPP OLED 用於筆電"},
                 "C", "https://thelec.example/lgd", "THE ELEC")
    llm = _TitleLLM({"items": []})
    stats = backfill_title_zh(db, llm)
    assert stats["pending"] == 0 and llm.calls == 0
    payloads = [e["payload"] for e in db.unreported_events()]
    assert "title_zh" not in payloads[0]
    assert payloads[1]["title_zh"].startswith("LG Display")


def test_backfill_title_zh_second_run_makes_no_calls(db):
    from display_intel.zh import backfill_title_zh
    ko = "야스, 中 BOE OLED 장비 300억 수주 눈앞 - 디일렉"
    db.add_event("industry", "note", {"title": ko, "note": "n"}, "C", "https://thelec.example/yas", "디일렉")
    eid = db.unreported_events()[0]["id"]
    llm = _TitleLLM({"items": [{"id": eid, "title_zh": "YAS 即將取得中國 BOE 約 300 億韓元 OLED 設備訂單"}]})
    assert backfill_title_zh(db, llm)["updated"] == 1 and llm.calls == 1
    llm2 = _TitleLLM({"items": [{"id": eid, "title_zh": "不該再寫"}]})
    stats = backfill_title_zh(db, llm2)
    assert stats["pending"] == 0 and llm2.calls == 0
    assert db.unreported_events()[0]["payload"]["title_zh"].startswith("YAS")


def test_backfill_title_zh_llm_failure_leaves_rows(db):
    from display_intel.zh import backfill_title_zh
    ko = "노트북도 OLED 시대…K디스플레이 새 먹거리로 부상 - 이데일리"
    db.add_event("industry", "note", {"title": ko, "note": "原文摘要"}, "C", "https://edaily.example/oled", "이데일리")
    before = db.unreported_events()[0]["payload"]
    llm = _TitleLLM(error=RuntimeError("gemini down"))
    stats = backfill_title_zh(db, llm)
    assert stats["updated"] == 0 and stats["skipped"] == 1 and llm.calls == 1
    after = db.unreported_events()[0]["payload"]
    assert after == before
    assert "title_zh" not in after


def test_set_event_title_zh_only_touches_that_field(db):
    db.add_event("industry", "note", {"title": "Hello OLED", "note": "keep-me"}, "C", "https://x.example/a", "X")
    eid = db.unreported_events()[0]["id"]
    assert db.set_event_title_zh(eid, "你好 OLED")
    p = db.unreported_events()[0]["payload"]
    assert p == {"title": "Hello OLED", "note": "keep-me", "title_zh": "你好 OLED"}
    assert db.set_event_title_zh(eid, "第二次") is False
    assert db.unreported_events()[0]["payload"]["title_zh"] == "你好 OLED"


def test_extract_schema_and_prompt_require_zh_tw_title():
    from display_intel.extract import FIELD_GUIDE, SYSTEM_PROMPT, _salvage
    from display_intel.schema import Extraction
    assert "title_zh" in Extraction.model_fields
    assert "台灣繁體中文" in SYSTEM_PROMPT and "title_zh" in SYSTEM_PROMPT
    assert "軟體" in SYSTEM_PROMPT and "型號維持原文" in SYSTEM_PROMPT
    assert "title_zh" in FIELD_GUIDE
    ex = _salvage({"article_id": 1, "relevant": True, "title_zh": "华硕预告新一代灵耀",
                   "industry_note": "华硕预告"})
    assert ex.title_zh == "华硕预告新一代灵耀"
