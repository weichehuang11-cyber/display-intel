"""Wave 7B（12、33、I38、I39、I41）：CIE 色域圖、分析頁分布圖、我的儀表板、點圖表看機型清單。
只用虛構的合成資料，不讀 data/panel-radar.sqlite，不連外。"""
from __future__ import annotations

import http.client
import json
import re
import shutil
import subprocess
import threading
from datetime import timedelta
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from panel_radar import web
from panel_radar.schema import Confidence, PanelRecord, PanelSpec

STATIC = Path(web.__file__).parent / "web_static"
PW = "test-only-password-7b01"


def rec(i, brand, tech, size, hz, p3, sdr, maker=None):
    at = web.now_utc() - timedelta(days=5 + i)
    model = f"Fake {i:02d}"
    return PanelRecord(key=f"{brand}|{model}|{size}|{tech}|", spec=PanelSpec(
        brand=brand, model=model, panel_tech=tech, size_inch=size, refresh_hz=hz, dci_p3_pct=p3, sdr_nits=sdr,
        panel_maker=maker), confidence=Confidence.A, source_url="https://example.com/fake-7b", source_name="虛構來源",
        first_seen=at, last_updated=at)


RECS = [rec(1, "Zeta", "OLED", 14.0, 120, 100, 400, "FakePanelA"), rec(2, "Zeta", "OLED", 16.0, 120, 98, 500, "FakePanelA"),
        rec(3, "Omicron", "IPS LCD", 13.3, 60, 72, 300, "FakePanelB"), rec(4, "Omicron", "IPS LCD", 15.6, 144, 80, 350),
        rec(5, "Kappa", "Mini-LED", 16.0, 165, 90, 600, "FakePanelB"), rec(6, "Kappa", "IPS LCD", 17.3, 240, 60, 300),
        rec(7, "Zeta", "OLED", 14.5, 90, 96, 450, "FakePanelA"), rec(8, "Lambda", "", None, None, None, None)]
ROWS = [web.model_row(r) for r in RECS]


def search_match(r, href):
    """照 app.js savedMatch 的 fb／ft／fm／fs1／fs2 規則（完全相同、數值範圍），確認連過去的查找頁款數和長條一樣。"""
    q = {k: v[0] for k, v in parse_qs(urlsplit(href).query).items()}
    if q.get("fb") and r["b"] != q["fb"] or q.get("ft") and r["t"] != q["ft"] or q.get("fm") and r["mk"] != q["fm"]:
        return False
    if "fs1" in q and not (r["sz"] and r["sz"] >= float(q["fs1"])):
        return False
    if "fs2" in q and not (r["sz"] and r["sz"] <= float(q["fs2"])):
        return False
    return True


def test_cie_chart_groups_and_drill():
    c = web.chart_cie(ROWS)
    assert c["n"] == 7 and [g["id"] for g in c["groups"]] == ["hi", "mid", "lo"]
    assert [g["n"] for g in c["groups"]] == [3, 2, 2]
    assert [e["p3"] for e in c["groups"][0]["drill"]["list"]] == [100, 98, 96]  # 覆蓋率高的排前面
    assert {t["name"] for t in c["tri"]} == {"sRGB", "DCI-P3", "Rec.2020"}
    first, last = c["locus"].split()[0], c["locus"].split()[-1]
    assert first == last  # 馬蹄形收口（紫線）
    m = web.chart_cie(ROWS, web.CIEM_W, web.CIEM_H, web.CIEM_PAD)
    assert m["w"] == web.CIEM_W < c["w"]  # 手機另畫一張
    many = [dict(ROWS[0], k=f"k{i}") for i in range(web.DRILL_MAX + 5)]
    d = web.chart_cie(many)["groups"][0]["drill"]
    assert d["n"] == web.DRILL_MAX + 5 and len(d["list"]) == web.DRILL_MAX and d["more"] == 5


def test_dist_links_match_search_counts():
    for dim in ("tech", "brand", "size"):
        items = web.dist_items(ROWS, dim)
        assert items and all(i["href"].startswith("/search?") for i in items)
        for i in items:
            assert sum(search_match(r, i["href"]) for r in ROWS) == i["n"], (dim, i)
    sizes = {i["label"]: i["n"] for i in web.dist_items(ROWS, "size")}
    assert sizes == {"13.9 吋以下": 1, "14～14.9 吋": 2, "15～15.9 吋": 1, "16～16.9 吋": 2, "17 吋以上": 1}
    hz = web.dist_items(ROWS, "refresh")
    assert [i["label"] for i in hz] == ["60 Hz", "90 Hz", "120 Hz", "144 Hz", "165 Hz", "240 Hz"]
    assert hz[2]["n"] == 2 and hz[2]["drill"]["n"] == 2 and hz[2]["did"] == "hz-120" and "href" not in hz[2]
    mk = web.maker_links(web.chart_makers(ROWS))
    for b in mk["bars"]:
        assert sum(search_match(r, b["href"]) for r in ROWS) == b["n"]


def test_bars_desktop_and_mobile_differ():
    items = web.dist_items(ROWS, "tech") + [{"label": "很長很長很長的虛構面板技術名稱", "n": 1, "href": "/search?ft=x"}]
    d, m = web.chart_bars(items), web.chart_bars(items, web.CHM_W, mobile=True)
    assert d["bh"] < m["bh"] and d["w"] == web.CH_W and m["w"] == web.CHM_W
    assert m["bars"][-1]["ml"].endswith("…") and d["bars"][-1]["ml"] == d["bars"][-1]["label"]
    assert d["total"] == 8 and web.chart_bars([])["bars"] == []
    assert {k for k, _ in web.DASH_CHARTS} == {"scatter", "makers", "cie", "tech", "size", "refresh", "brand", "oled"}


@pytest.fixture()
def site(tmp_path):
    app = web.App(web.Settings(state_dir=tmp_path / "state", password=PW, cookie_secure=False), {})
    app.snap = web.Snapshot(built=web.now_utc(), records={r.key: r for r in RECS}, rows=ROWS,
                            base_updated={r.key: r.last_updated.isoformat() for r in RECS}, events={}, issues=[],
                            issue_by_date={}, issue_search=[], analysis={}, signals=[], commit="test", data_at="",
                            last_run={}, overlay={}, market=[])
    srv = ThreadingHTTPServer(("127.0.0.1", 0), web.make_handler(app))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    token, _ = app.auth.login(PW, "127.0.0.1")
    port = srv.server_address[1]

    def get(path):
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        c.request("GET", path, headers={"Cookie": "di_s=" + token, "Sec-Fetch-Site": "same-origin"})
        r = c.getresponse()
        out = (r.status, r.read().decode("utf-8"))
        c.close()
        return out

    yield get
    srv.shutdown()


def test_analysis_page_has_dashboard_and_new_charts(site):
    st, page = site("/analysis")
    assert st == 200
    assert 'id="mydash"' in page and 'id="mydash-list"' in page and 'id="mydash-guess"' in page
    ids = re.findall(r'<figure class="dashable" data-dash="([a-z]+)"', page)
    assert sorted(ids) == sorted(k for k, _ in web.DASH_CHARTS)
    assert page.count('class="small dashadd"') == len(ids)
    for cid in ("ch-cie", "ch-cie-m", "ch-tech", "ch-tech-m", "ch-size", "ch-refresh-m", "ch-brand"):
        assert f'id="{cid}"' in page
    assert 'class="locus"' in page and page.count('class="gam ') == 6
    all_ids = re.findall(r'\sid="([^"]+)"', page)
    assert len(all_ids) == len(set(all_ids))  # 頁內 id 不重複，儀表板複製時才改得乾淨
    for did in re.findall(r'data-drill="([^"]+)"', page):
        assert f'id="{did}"' in page
    assert 'href="/search?ft=OLED"' in page and 'href="/search?fm=FakePanelA"' in page
    assert "style=" not in page.split("<main", 1)[1]


def test_app_js_dashboard_rules_and_hook():
    js = (STATIC / "app.js").read_text(encoding="utf-8")
    css = (STATIC / "app.css").read_text(encoding="utf-8")
    i, j = js.index("Wave 7B（I38／I39／I41）"), js.index("// 發想室：")
    assert i < j and "innerHTML" not in js
    blk = js[i:j]
    for s in ("di-dash", "di-dash-log", "dragstart", "drop", "dashup", "dashdn", "a.drillink", "log.hit++", "log.miss++"):
        assert s in blk
    assert ".draghandle{display:none}" in css and "@media (max-width:640px)" in css.split("Wave 7B")[1]
    node = shutil.which("node")
    if not node:
        pytest.skip("沒有 node，純函式改由上面的字串檢查")
    start, end = blk.index("var DASH7B="), blk.index("(function(){")
    code = blk[start:end] + """
var r={};var k=['a','b','c','d'];
r.clean=DASH7B.clean(['a','x','a','b',3],k);
r.up=DASH7B.move(['a','b','c'],'c',-1);r.edge=DASH7B.move(['a','b'],'a',-1);
r.drop=DASH7B.dropBefore(['a','b','c'],'c','a');r.dropEnd=DASH7B.dropBefore(['a','b','c'],'a',null);
var log=DASH7B.logClean({c:{b:5,c:2,'<x>':9,d:7},hit:'1',no:['d']});r.log=log;
r.guess=DASH7B.guess(log,['a'],k);r.none=DASH7B.guess(log,['a','b'],k);
console.log(JSON.stringify(r));"""
    out = json.loads(subprocess.run([node, "-e", code], capture_output=True, text=True, timeout=20, check=True).stdout)
    assert out["clean"] == ["a", "b"] and out["up"] == ["a", "c", "b"] and out["edge"] == ["a", "b"]
    assert out["drop"] == ["c", "a", "b"] and out["dropEnd"] == ["b", "c", "a"]
    assert out["log"]["c"] == {"b": 5, "c": 2, "d": 7} and out["log"]["hit"] == 1
    assert out["guess"] == "b" and out["none"] is None  # d 被說過不用、c 點不到 3 次
