"""Wave 4A：10 料號已抽取規格、192 欄位缺漏率、153 新料號追蹤、154 料號額外命名規則。只用虛構資料。"""

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from jinja2 import Environment, FileSystemLoader, select_autoescape

from display_intel import analytics, panel_decode as pd, web
from display_intel.schema import Confidence, PanelRecord, PanelSpec


def rec(key, conf="B", fs=datetime(2026, 3, 1, 4, tzinfo=timezone.utc), **spec):
    spec.setdefault("brand", "Acme")
    spec.setdefault("model", key)
    return PanelRecord(key=key, spec=PanelSpec(**spec), confidence=Confidence(conf), source_url="https://example.test/x",
                       source_name="example", first_seen=fs, last_updated=fs)


def snap(*recs, events=None):
    return SimpleNamespace(records={r.key: r for r in recs}, events=events or {})


def render(pu):
    env = Environment(loader=FileSystemLoader(str(web.HERE / "templates" / "web")), autoescape=select_autoescape(default=True))
    env.filters["num"] = web._num
    env.filters["tw"] = web.tw
    return env.get_template("panel.html").render(pu=pu)


@pytest.fixture(autouse=True)
def _reset_extra():
    pd.configure_extra_rules({})
    yield
    pd.configure_extra_rules({})


# ---------- 10 ----------
def test_specs_listed_per_value_not_merged():
    s = snap(rec("a", model="Book 16", panel_model="ZZ999AAA-1", panel_maker="BOE", sdr_nits=400, refresh_hz=120),
             rec("b", model="Pro 16", panel_model="zz999aaa 1", sdr_nits=500, refresh_hz=120),
             rec("c", conf="E", model="Bad", panel_model="ZZ999AAA1", sdr_nits=9999))
    pu = web.panel_usage(s, "ZZ999AAA-1")
    specs = {x["label"]: x for x in pu["specs"]}
    assert [v["v"] for v in specs["SDR 亮度 nits"]["vals"]] == ["400", "500"]
    assert specs["SDR 亮度 nits"]["diff"] is True
    assert specs["刷新率 Hz"]["vals"] == [{"v": "120", "who": ["Acme Book 16", "Acme Pro 16"]}]
    assert specs["面板廠"]["vals"] == [{"v": "BOE", "who": ["Acme Book 16"]}]
    assert "9999" not in str(pu["specs"])  # E 不算
    assert "面板技術" not in specs  # 沒寫的不臆造
    html = render(pu)
    assert "這個料號已抽取的規格" in html and "400" in html and "500" in html


def test_specs_none_when_no_values():
    s = snap(rec("a", panel_model="ZZ111AAA"))
    pu = web.panel_usage(s, "ZZ111AAA")
    assert pu["rows"] and pu["specs"] == []
    assert 'id="panel-specs-none"' in render(pu)


def test_specs_unknown_part():
    s = snap(rec("a", panel_model="ZZ111AAA", sdr_nits=300))
    pu = web.panel_usage(s, "NOPE000")
    assert pu["rows"] == [] and pu["specs"] == []
    html = render(pu)
    assert 'id="panel-none"' in html and "這個料號已抽取的規格" not in html


def test_specs_maker_not_inferred():
    # BOE 料號但紀錄沒寫面板廠：規格清單不放面板廠（推算只在料號說明）
    s = snap(rec("a", panel_model="NE160QDM-NY1", sdr_nits=500))
    labels = [x["label"] for x in web.panel_usage(s, "NE160QDM-NY1")["specs"]]
    assert "面板廠" not in labels and "SDR 亮度 nits" in labels


# ---------- 192 ----------
def test_field_gap_rates():
    recs = [rec("a", panel_tech="OLED", size_inch=16), rec("b", size_inch=14)]
    g = analytics.field_gap_rates(recs)
    rows = {r["label"]: r for r in g["rows"]}
    assert g["total"] == 2
    assert len(g["rows"]) == len(analytics.KEY_FIELDS)
    assert rows["面板技術"] == {"label": "面板技術", "missing": 1, "total": 2, "pct": 50.0}
    assert rows["尺寸"]["missing"] == 0 and rows["尺寸"]["pct"] == 0.0
    assert rows["刷新率"]["pct"] == 100.0


def test_field_gap_rates_zero_denominator():
    g = analytics.field_gap_rates([])
    assert g["total"] == 0 and all(r["pct"] is None for r in g["rows"])
    html = render(web.panel_usage(snap(), ""))
    assert "沒有資料，無法計算" in html and "0.0%" not in html and "0%" not in html


def test_gaps_exclude_e_and_shown_without_query():
    s = snap(rec("a", panel_tech="OLED"), rec("b", conf="E"))
    pu = web.panel_usage(s, "")
    assert pu["gaps"]["total"] == 1
    html = render(pu)
    assert 'id="field-gaps"' in html and "0／1" in html


# ---------- 153 ----------
def test_new_parts_sorted_and_undated():
    old = rec("a", fs=datetime(2026, 1, 5, 4, tzinfo=timezone.utc), panel_model="NE160QDM-NY1")
    old2 = rec("a2", fs=datetime(2026, 6, 5, 4, tzinfo=timezone.utc), panel_model="ne160qdm ny1", panel_maker="京东方")
    new = rec("b", fs=datetime(2026, 9, 1, 4, tzinfo=timezone.utc), panel_model="ATNA60CL01-0")
    nodate = rec("c", panel_model="QQ12345").model_copy(update={"first_seen": None})
    edid = rec("d", panel_model="BOE0AAE")
    vendor = rec("e", panel_model="LEN140WQ+")
    hidden = rec("f", conf="E", panel_model="B140HAN06")
    np_ = web.new_panel_parts(snap(old, old2, new, nodate, edid, vendor, hidden))
    assert [r["norm"] for r in np_["dated"]] == ["ATNA60CL010", "NE160QDMNY1"]
    ne = np_["dated"][1]
    assert ne["date"] == "2026-01-05" and ne["maker"] == "BOE" and ne["inferred"] is False and ne["models"] == 2
    at = np_["dated"][0]
    assert at["maker"] == "Samsung Display" and at["inferred"] is True
    assert [r["norm"] for r in np_["undated"]] == ["QQ12345"]
    assert np_["undated"][0]["maker"] == ""
    html = render(web.panel_usage(snap(old, new, nodate), ""))
    assert 'id="new-parts"' in html and 'id="new-parts-undated"' in html and "日期待補" in html and "推算" in html
    assert html.index("ATNA60CL01-0") < html.index("NE160QDM-NY1")


def test_new_parts_uses_change_event_date():
    r = rec("a", fs=datetime(2026, 1, 1, 4, tzinfo=timezone.utc), panel_model="NE160QDM-NY1")
    ev = {"a": [{"iso": "2026-04-02T04:00:00+00:00", "raw": {"panel_model": ["X", "NE160QDM-NY1"]}}]}
    assert web.new_panel_parts(snap(r, events=ev))["dated"][0]["date"] == "2026-04-02"


# ---------- 154 ----------
def test_extra_rules_only_apply_when_unresolved():
    before = {p: pd.decode(p) for p in ["NE160QDM-NY1", "ATNA60CL01", "B140HAN06", "LP160WQ1", "BOE0AAE", "TL160ABC", "ZZ1"]}
    assert before["TL160ABC"] is None
    pd.configure_extra_rules({"panel_extra_rules": [
        {"pattern": r"^TL(\d{3})", "maker": "天马", "size": "3d"},
        {"pattern": r"^NE", "maker": "Fake"},  # 既有規則已解出 NE…，不得改變
        {"pattern": r"^B", "maker": "Fake2"},
        {"pattern": "([", "maker": "Bad"},  # 不合法略過
        {"pattern": "^QQ"},  # 沒寫 maker 略過
        {"pattern": "^RR", "maker": "X", "size": "3d"},  # 要推尺寸卻沒有群組，略過
    ]})
    assert len(pd.EXTRA_RULES) == 3
    for p in ["NE160QDM-NY1", "ATNA60CL01", "B140HAN06", "LP160WQ1", "BOE0AAE"]:
        assert pd.decode(p) == before[p]
    assert pd.decode("TL160ABC") == {"maker": "Tianma", "size_inch": 16.0, "res": None, "extra_rule": True}
    assert pd.decode("ZZ1") is None and pd.decode("QQ12") is None and pd.decode("RR160") is None
    pd.configure_extra_rules({})
    assert pd.decode("TL160ABC") is None
