"""Wave 3B：分析頁自訂期間（I36）、自選交叉（I37）、OLED 滲透率（156）、品牌各系列（157）、同尺寸同解析度（162）。

全部用虛構的品牌與型號（Fakebrand、Zeta 等），不碰真實資料庫。
"""

import sys
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from jinja2 import Environment, FileSystemLoader, select_autoescape  # noqa: E402

from display_intel import analytics, archive, web  # noqa: E402
from display_intel.schema import Confidence, PanelRecord, PanelSpec  # noqa: E402

TODAY = date(2026, 12, 28)


def rec(key, brand, model, *, size=14.0, w=2880, h=1800, tech="OLED", hz=120, sdr=400, day="2026-12-20",
        conf=Confidence.C, launch=None):
    d = datetime.fromisoformat(day)
    return PanelRecord(key=key, spec=PanelSpec(brand=brand, model=model, size_inch=size, res_w=w, res_h=h, panel_tech=tech,
                                               refresh_hz=hz, sdr_nits=sdr, launch_period=launch),
                       confidence=conf, source_url="https://example.invalid/a", source_name="虛構來源",
                       first_seen=d, last_updated=d, ppi=200.0, flags=[], panel_spec_fields=[], corroborated={},
                       field_sources={})


def sample():
    rs = []
    # 最近（12 月）：Fakebrand 兩個系列，Solo 牌只有一個系列
    for i in range(6):
        rs.append(rec(f"z{i}", "Fakebrand", f"Zeta {14 + (i % 2) * 2} Mk{i}", size=14.0 if i % 2 == 0 else 16.0,
                      tech="OLED" if i < 4 else "IPS LCD", hz=120 if i % 2 == 0 else 240))
    for i in range(6):
        rs.append(rec(f"o{i}", "Fakebrand", f"Omega 14 X{i}", size=14.0, tech="IPS LCD", hz=60 if i < 3 else 165,
                      w=1920, h=1200))
    rs.append(rec("s0", "Solobrand", "Uno 13 A", size=13.3, tech="IPS LCD", hz=60, w=1920, h=1080))
    rs.append(rec("s1", "Solobrand", "Uno 15 B", size=15.6, tech="OLED", hz=120, w=2880, h=1620))
    # 舊的（2026 年 3 月）：只有 2 款
    rs.append(rec("old1", "Fakebrand", "Zeta Old 1", day="2026-03-05", tech="IPS LCD"))
    rs.append(rec("old2", "Fakebrand", "Zeta Old 2", day="2026-03-06", tech="IPS LCD"))
    # 待確認（E）不算
    rs.append(rec("e1", "Fakebrand", "Zeta Hidden", conf=Confidence.E))
    return rs


def snap_of(rs):
    return SimpleNamespace(records={r.key: r for r in rs})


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


# ---------- I36 自訂期間 ----------

def test_period_changes_stats_and_empty_period_says_no_data():
    rs = sample()
    all_ = analytics.period_stats(rs)
    assert all_["n"] == 16  # E 不算
    p30 = analytics.parse_period("30", today=TODAY)
    recent = analytics.period_stats(rs, p30["start"], p30["end"])
    assert recent["n"] == 14
    march = analytics.parse_period("", "2026-03-01", "2026-03-31", today=TODAY)
    st = analytics.period_stats(rs, march["start"], march["end"])
    assert st["n"] == 2 and st["oled_pct"] == 0
    assert recent["oled_pct"] != all_["oled_pct"] or recent["n"] != all_["n"]
    empty = analytics.parse_period("", "2020-01-01", "2020-02-01", today=TODAY)
    assert analytics.period_stats(rs, empty["start"], empty["end"]) == {"empty": True, "n": 0}


def test_parse_period_bad_date_and_swapped():
    p = analytics.parse_period("", "2026-13-40", "", today=TODAY)
    assert p["error"] and p["start"] is None
    p = analytics.parse_period("", "2026-12-31", "2026-01-01", today=TODAY)
    assert p["start"] == date(2026, 1, 1) and p["end"] == date(2026, 12, 31)
    assert analytics.parse_period("999", today=TODAY)["start"] is None  # 不在選單的天數＝全部


# ---------- I37 自選交叉 ----------

def test_custom_crosstab_size_by_refresh():
    rs = sample()
    t = analytics.custom_crosstab(rs, "尺寸", "刷新率")
    assert not t.get("error") and t["rname"] == "尺寸" and t["cname"] == "刷新率"
    names = [r["name"] for r in t["rows"]]
    assert "14 吋級" in names and "16 吋級" in names
    assert analytics.custom_crosstab(rs, "", "") is None
    assert analytics.custom_crosstab(rs, "尺寸", "尺寸")["error"]
    assert analytics.custom_crosstab(rs, "尺寸", "不存在")["error"]
    nod = analytics.custom_crosstab(rs, "尺寸", "刷新率", date(2020, 1, 1), date(2020, 2, 1))
    assert nod["error"] == "這段期間沒有資料。"


# ---------- 156 OLED 滲透率 ----------

def test_oled_trend_gap_quarter_left_blank_not_zero():
    def row(q, n, oled):
        return {"quarter": q, "n": n, "counts": {"OLED": oled, "LCD": n - oled}}
    qt = {"quarters": ["2026 Q1", "2026 Q3"],
          "dims": [{"name": "面板技術", "rows": [row("2026 Q1", 10, 2), row("2026 Q3", 8, 4)]}]}
    ot = analytics.oled_trend(qt)
    assert [r["quarter"] for r in ot["rows"]] == ["2026 Q1", "2026 Q2", "2026 Q3"]
    assert [r["pct"] for r in ot["rows"]] == [20, None, 50]
    assert analytics.oled_trend(None) is None
    assert analytics.oled_trend({"quarters": ["2026 Q1"], "dims": []}) is None


def test_oled_trend_from_real_quarterly_trends():
    rs = [rec(f"q{i}", "Fakebrand", f"Zeta Q {i}", launch="2026 Q1", tech="OLED" if i < 3 else "IPS LCD") for i in range(6)]
    rs += [rec(f"r{i}", "Fakebrand", f"Omega Q {i}", launch="2026 Q3", tech="OLED" if i < 1 else "IPS LCD") for i in range(5)]
    ot = analytics.oled_trend(analytics.quarterly_trends(rs))
    assert [(r["quarter"], r["pct"]) for r in ot["rows"]] == [("2026 Q1", 50), ("2026 Q2", None), ("2026 Q3", 20)]


# ---------- 157 品牌各系列 ----------

def test_brand_series_two_series_side_by_side_and_single_series():
    rs = sample()
    bs = analytics.brand_series(rs, "Fakebrand")
    names = {r["series"] for r in bs["rows"]}
    assert names == {"Zeta", "Omega"} and not bs["only_one"]
    zeta = next(r for r in bs["rows"] if r["series"] == "Zeta")
    assert zeta["n"] == 8 and zeta["oled"] == 50
    one = analytics.brand_series(rs, "Solobrand")
    assert one["only_one"] and one["rows"][0]["series"] == "Uno"
    assert analytics.brand_series(rs, "") is None
    assert analytics.brand_series(rs, "Nobrand")["rows"] == []


# ---------- 162 同尺寸同解析度 ----------

def test_size_res_table_match_and_none():
    snap = snap_of(sample())
    t = web.size_res_table(snap, "14", "2880x1800")
    keys = {r["k"] for r in t["rows"]}
    assert keys == {"z0", "z2", "z4", "old1", "old2"} and not t["error"]
    none = web.size_res_table(snap, "13.3", "3840x2400")
    assert none["rows"] == [] and "沒有" in none["error"]
    assert web.size_res_table(snap, "", "") is None
    assert web.size_res_table(snap, "14", "")["error"]
    opts = web.size_res_options(snap)
    assert "14" in opts["sizes"] and "2880x1800" in opts["res"]


# ---------- 頁面 ----------

def _render_analysis(q):
    snap = snap_of(sample())
    cu = web.analysis_custom(snap, q, today=TODAY)
    an = {"oled_trend": {"rows": [{"quarter": "2026 Q1", "n": 10, "oled": 2, "pct": 20},
                                  {"quarter": "2026 Q2", "n": 0, "oled": 0, "pct": None}]}}
    sc = {"pts": [], "n": 0}
    mkc = {"bars": [], "total": 0}
    return env().get_template("analysis.html").render(an=an, cu=cu, sc=sc, mkc=mkc, scm=None, mkcm=None, ch_w=640, ch_h=320,
                                                       ch_pad=44, chm_w=360, chm_h=280, chm_pad=44, **BASE_CTX)


def test_analysis_page_renders_custom_sections():
    html = _render_analysis({"p": "30", "r": "尺寸", "c": "刷新率", "b": "Fakebrand"})
    assert 'id="customcross"' in html and "14 吋級" in html
    assert 'id="seriestable"' in html and "Zeta" in html and "Omega" in html
    assert "2026 Q2" in html and "無資料" in html and 'id="ch-oled"' in html
    assert '<details class="ansec" open>' in html  # DI-UI-11 的收合區塊還在


def test_analysis_page_empty_period_and_single_series():
    html = _render_analysis({"from": "2020-01-01", "to": "2020-01-31", "b": "Solobrand"})
    assert "沒有資料" in html
    html = _render_analysis({"b": "Solobrand"})
    assert "沒有其他系列可以對照" in html


def test_rank_page_renders_same_size_res():
    snap = snap_of(sample())
    ctx = dict(rows=[], metrics=web.RANK_METRICS, sizes=web.RANK_SIZES, f="refresh_hz", sz="", t="", d=False, top=30,
               sro=web.size_res_options(snap), **BASE_CTX)
    tpl = env().get_template("rank.html")
    html = tpl.render(sr=web.size_res_table(snap, "14", "2880x1800"), cs="14", cr="2880x1800", **ctx)
    assert 'id="sametable"' in html and "Zeta 14 Mk0" in html
    html = tpl.render(sr=web.size_res_table(snap, "13.3", "3840x2400"), cs="13.3", cr="3840x2400", **ctx)
    assert "沒有 13.3 吋 3840×2400 的機型" in html
