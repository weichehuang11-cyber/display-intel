"""Wave 4B：時程表（47）、面板量產時程（165）、週摘要草稿（I67）、主題簡報大綱（I68）、查找頁虛擬捲動（I82）。

全部用虛構的品牌、型號與面板廠（Fakebrand、Zeta、Fakefab 等），不讀 data/intel.sqlite。
"""

import inspect
import re
import sys
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from jinja2 import Environment, FileSystemLoader, select_autoescape  # noqa: E402

from display_intel import archive, report, web  # noqa: E402
from display_intel.schema import Confidence, PanelRecord, PanelSpec  # noqa: E402

APP_JS = ROOT / "src" / "display_intel" / "web_static" / "app.js"


def rec(key, brand, model, *, launch=None, conf=Confidence.C, tech="OLED", size=14.0, hz=120, day="2026-12-20"):
    d = datetime.fromisoformat(day)
    return PanelRecord(key=key, spec=PanelSpec(brand=brand, model=model, size_inch=size, res_w=2880, res_h=1800,
                                               panel_tech=tech, refresh_hz=hz, sdr_nits=400, launch_period=launch),
                       confidence=conf, source_url="https://example.invalid/a", source_name="虛構來源",
                       first_seen=d, last_updated=d, ppi=240.0, flags=[], panel_spec_fields=[], corroborated={},
                       field_sources={})


def card(key, brand, model, screen='14"・OLED'):
    return {"key": key, "brand": brand, "model": model, "screen": screen}


def issue(new=(), updated=(), rumor=(), fab=(), platform=(), industry=()):
    sec = {"new": list(new), "updated": list(updated), "rumor_confirmed": [], "rumor": list(rumor)}
    return {"sections": sec, "fab": list(fab), "platform": list(platform), "industry": list(industry),
            "counts": {k: len(v) for k, v in sec.items()} | {"fab": len(fab), "platform": len(platform),
                                                             "industry": len(industry)}}


def sample_snap():
    rs = [
        rec("late", "Fakebrand", "Zeta 16", launch="2027 Q1"),
        rec("early", "Fakebrand", "Zeta 14", launch="2026-11"),
        rec("mid", "Otherbrand", "Nova 13", launch="2026年12月", conf=Confidence.D, tech="IPS LCD"),
        rec("yearonly", "Otherbrand", "Nova 15", launch="2026"),
        rec("none1", "Fakebrand", "Omega 14", launch=None),
        rec("none2", "Fakebrand", "Omega 16", launch="  "),
        rec("hidden", "Fakebrand", "Hidden 1", launch="2025-01", conf=Confidence.E),
    ]
    iss_new = issue(new=[card("early", "Fakebrand", "Zeta 14"), card("late", "Fakebrand", "Zeta 16")],
                    updated=[card("mid", "Otherbrand", "Nova 13")],
                    rumor=[card("yearonly", "Otherbrand", "Nova 15")],
                    fab=[{"maker": "Fakefab", "site": "B99", "status": "量產", "summary": "第 8.6 代虛構產線開始出貨"},
                         {"maker": "Nofab", "site": "", "status": "", "summary": "虛構消息，沒寫狀態"}],
                    platform=[{"vendor": "FakeChip", "tech": "SyncX", "summary": "虛構平台技術"}],
                    industry=[{"title": "虛構產業新聞", "note": ""}])
    iss_old = issue(fab=[{"maker": "Fakefab", "site": "B99", "status": "量產", "summary": "第 8.6 代虛構產線開始出貨"},
                         {"maker": "Trialfab", "site": "T1", "status": "試產", "summary": "虛構試產"}])
    by_date = {"2026-12-20": iss_new, "2026-12-13": iss_old, "2026-12-06": issue()}
    return SimpleNamespace(records={r.key: r for r in rs}, issue_by_date=by_date,
                           issues=[{"date": d, "counts": by_date[d]["counts"]} for d in sorted(by_date, reverse=True)])


def env():
    e = Environment(loader=FileSystemLoader(str(ROOT / "src" / "display_intel" / "templates" / "web")),
                    autoescape=select_autoescape(default=True, default_for_string=True))
    e.filters["pct"] = lambda v: "" if v is None else f"{v * 100:.0f}%"
    e.filters["num"] = web._num
    e.filters["tw"] = web.tw
    e.globals.update(version="test", safe_url=archive.safe_url, static_v="x")
    return e


BASE_CTX = dict(snap=None, unseen_count=0, sync={}, settings=None, sync_at="", nav_main=[], nav_more=[], nav_tabs=[],
                nav_tab_more=[])


def render(q):
    return env().get_template("timeline.html").render(**BASE_CTX, **web.timeline_ctx(sample_snap(), q))


# ---------- 47 時程表 ----------

def test_timeline_sorted_by_start_and_counts_missing():
    tl = web.launch_timeline(sample_snap())
    assert [x["k"] for x in tl["rows"]] == ["early", "mid", "late"]  # 2026-11 → 2026-12 → 2027 Q1
    assert [g["label"] for g in tl["groups"]] == ["2026-11", "2026-12", "2027 Q1"]
    assert tl["rows"][0]["start"] == date(2026, 11, 1)
    assert tl["none"] == 2  # 空白與只有空格；E 不算
    assert tl["unparsed"] == 1  # 只寫年份
    assert all(x["k"] != "hidden" for x in tl["rows"])
    html = render({})
    assert "無時程 2 筆" in html and "時程寫法無法解析 1 筆" in html
    assert html.index("Zeta 14") < html.index("Nova 13") < html.index("Zeta 16")
    assert "Omega 14" not in html  # 沒時程的不列入


# ---------- 165 面板量產時程 ----------

def test_fab_schedule_mass_production_and_blank_status():
    fs = web.fab_schedule(sample_snap())
    mass = fs["mass"]
    assert len(mass) == 1 and mass[0]["maker"] == "Fakefab" and mass[0]["site"] == "B99"
    assert mass[0]["dates"] == ["2026-12-13", "2026-12-20"]  # 出現期別，兩期合併
    nost = [r for r in fs["rows"] if r["maker"] == "Nofab"][0]
    assert nost["status"] == "" and fs["no_status"] == 1
    assert web.FAB_MASS == report.FAB_STATUS["mass_production"] == "量產"
    html = render({})
    assert 'id="fabtable"' in html and "<b>量產</b>" in html and "試產" in html
    # 沒寫狀態的那一列狀態欄是空的，不推定日期
    row = re.search(r"<tr><td>Nofab</td>.*?</tr>", html, re.S).group(0)
    assert "<td></td><td>虛構消息，沒寫狀態</td>" in row


def test_fab_schedule_empty():
    snap = SimpleNamespace(records={}, issue_by_date={"2026-12-20": issue()}, issues=[{"date": "2026-12-20", "counts": {}}])
    assert web.fab_schedule(snap)["rows"] == []


# ---------- I67 週摘要草稿 ----------

def test_weekly_draft_has_highlights_in_editable_textarea_and_no_mail():
    html = render({"draft": "1"})
    m = re.search(r'<textarea id="drafttext"[^>]*>(.*?)</textarea>', html, re.S)
    assert m, "要有可編輯的 textarea"
    assert "readonly" not in m.group(0).split(">")[0] and "disabled" not in m.group(0).split(">")[0]
    text = m.group(1)
    assert "2026-12-20 期" in text  # 預設最新一期
    assert "新機（2 款）" in text and "Fakebrand Zeta 14" in text
    assert "規格更新（1 款）" in text and "傳聞（未證實）（1 款）" in text
    assert "產線：Fakefab B99（量產）" in text and "平台：FakeChip SyncX" in text
    assert "不會自動寄出" in text
    assert "產生週摘要草稿" in html
    assert 'method="post"' not in html.lower() and "寄信" not in html and "/api/" not in html
    # ?d= 指定期
    old = web.timeline_ctx(sample_snap(), {"draft": "1", "d": "2026-12-13"})["draft"]
    assert "2026-12-13 期" in old and "Trialfab" in old
    # 沒按按鈕前不產生
    assert web.timeline_ctx(sample_snap(), {})["draft"] is None


def test_weekly_draft_rule_based_no_llm():
    src = inspect.getsource(report.weekly_summary_draft) + inspect.getsource(report.topic_outline)
    assert "llm" not in src
    assert "無資料" in report.weekly_summary_draft(None, "2026-01-01")
    empty = report.weekly_summary_draft(issue(), "2026-12-06")
    assert "本期沒有新機" in empty


# ---------- I68 主題簡報大綱 ----------

def test_topic_outline_with_data_and_no_data():
    snap = sample_snap()
    txt = web.topic_outline_text(snap, "brand:Fakebrand")
    assert txt.startswith("簡報大綱：品牌 Fakebrand")
    assert "一、概況" in txt and "二、重點" in txt and "三、代表機型" in txt
    assert "Fakebrand Zeta 14" in txt and "Hidden 1" not in txt  # E 不算
    assert "無資料" in web.topic_outline_text(snap, "brand:Nosuchbrand")
    assert "無資料" in web.topic_outline_text(snap, "issue:2026-12-06")  # 空的一期
    assert "無資料" in web.topic_outline_text(snap, "bogus:x")
    iss = web.topic_outline_text(snap, "issue:2026-12-20")
    assert "新機：2 款" in iss and "Fakebrand Zeta 16" in iss
    tech = web.topic_outline_text(snap, "tech:IPS LCD")
    assert "Otherbrand Nova 13" in tech and "傳聞 D 1 款" in tech
    kinds = {g["kind"]: [o["v"] for o in g["opts"]] for g in web.outline_topics(snap)}
    assert "brand:Fakebrand" in kinds["brand"] and "issue:2026-12-20" in kinds["issue"]
    html = render({"topic": "brand:Nosuchbrand"})
    m = re.search(r'<textarea id="outlinetext"[^>]*>(.*?)</textarea>', html, re.S)
    assert m and "無資料" in m.group(1)


# ---------- I82 虛擬捲動 ----------

def test_search_virtual_scroll_no_500_cap():
    js = APP_JS.read_text(encoding="utf-8")
    assert "slice(0,500)" not in js and "只列前 500" not in js
    assert "function vrender" in js and "function vpad" in js
    assert "addEventListener('scroll',vrSoon" in js
    assert "s*h" in js and "(n-e)*h" in js  # 上下佔位
    assert "last.forEach(function(r){lines.push" in js  # CSV 仍用完整 last
    assert "hits.sort(" in js and "var hits=DATA.filter(" in js  # 篩選與排序照舊


def test_rank_links_to_timeline():
    html = (ROOT / "src" / "display_intel" / "templates" / "web" / "rank.html").read_text(encoding="utf-8")
    assert 'href="/timeline"' in html
