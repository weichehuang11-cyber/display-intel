"""瘦身 3 DI-110（12-29）：類似機型提示只列值得看的、其他收進「其他可能」；預覽可以打機型名稱；機型頁有「先預覽影響」。
沿用 test_rumor_review 的虛構機型（Alpha Book 14 的 SDR 已人工更正 300 → 400）。"""
import urllib.parse

from display_intel import corrections, web
from display_intel.schema import Confidence, PanelRecord, PanelSpec

from test_rumor_review import NOW, _req, site  # noqa: F401  （site 是 pytest fixture）


def _r(key, brand, model, price=None, pm=None):
    return PanelRecord(key=key, spec=PanelSpec(brand=brand, model=model, price=price, panel_model=pm),
                       confidence=Confidence.B, source_url="https://example.com", source_name="S", first_seen=NOW, last_updated=NOW)


def test_di110_strong_hints_first_weak_after():
    recs = [_r("a", "Fakebrand", "Book Pro 16", 3399), _r("b", "Fakebrand", "Book Air 13", None),
            _r("c", "Fakebrand", "Book Air 15", 1500), _r("d", "Fakebrand", "Note 14", 1490)]
    rules = [{"key": "a", "field": "price", "old": None, "new": 3399, "old_known": False},   # 原值不明 → 只靠系列
             {"key": "c", "field": "price", "old": 1490, "new": 1299, "old_known": True}]    # 原值相近 → 值得看
    hints = corrections.rule_hints(rules, recs)
    known = [h["old_known"] for h in hints]
    assert known == sorted(known, reverse=True) and known[0] is True and False in known  # 值得看的排前面


def test_di110_corrections_page_folds_weak_hints(site):  # noqa: F811
    app, cfg, base, c, tmp = site
    _, _, page = _req(base + "/corrections", c)
    hs = page.split('id="hints"')[1].split("</section>")[0]
    assert "Alpha Book 16" in hs and "Bravo Kilo 14" in hs  # 原值相同／相近的照樣列出
    strong = hs.split('id="hints-weak"')[0]
    assert "原值不明" not in strong


def test_di110_preview_by_model_name(site):  # noqa: F811
    app, cfg, base, c, tmp = site
    _, _, page = _req(base + "/corrections?pk=" + urllib.parse.quote("alpha book 16") + "&pf=sdr_nits&pv=420", c)
    assert 'id="impact"' in page and "Alpha Book 16" in page.split('id="preview"')[1]  # 只對到一款就直接預覽
    _, _, page = _req(base + "/corrections?pk=" + urllib.parse.quote("Alpha Book") + "&pf=sdr_nits&pv=420", c)
    cands = page.split('id="pk-cands"')[1].split("</ul>")[0]
    assert "Alpha Book 14" in cands and "Alpha Book 16" in cands and "pf=sdr_nits" in cands and "pv=420" in cands
    _, _, page = _req(base + "/corrections?pk=" + urllib.parse.quote("Alpha|Book 16") + "&pf=sdr_nits&pv=420", c)
    assert 'id="impact"' in page  # 原本的 key 也照樣可以
    _, _, page = _req(base + "/corrections?pk=nothing-like-this&pf=sdr_nits&pv=1", c)
    assert "找不到這個機型（可以打品牌和機型名稱" in page
    assert app.state.pending() == []  # 預覽不寫入


def test_di110_model_page_has_preview_button(site):  # noqa: F811
    app, cfg, base, c, tmp = site
    _, _, page = _req(base + "/model?k=" + urllib.parse.quote("Alpha|Book 16", safe=""), c)
    assert 'id="fixpreview"' in page and "先預覽影響" in page
    from pathlib import Path
    js = (Path(web.__file__).parent / "web_static/app.js").read_text(encoding="utf-8")
    assert "fxp.addEventListener('click'" in js and "/corrections?pk=" in js and "#preview" in js
