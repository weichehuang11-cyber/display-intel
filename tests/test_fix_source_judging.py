"""DI-016（重開）、DI-090、DI-096（12-29 交互攻擊、裁判確認）：比價／二手／批發網站不算新機、標題相似但型號數字不同不算轉載、
長寬比 MacBook 那種另成一桶、寬高顛倒照橫的算。全部用虛構資料。"""
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import pytest

from display_intel import analytics, derive, verify
from display_intel.db import DB
from display_intel.schema import PanelSpec, RawArticle


@pytest.mark.parametrize("url", ["https://www.accio.com/plp/x", "https://preisvergleich.heise.de/x", "https://geizhals.de/x",
                                 "https://www.kleinanzeigen.de/s-anzeige/x", "https://www.idealo.de/x", "https://limalaptops.pe/x"])
def test_di016_listing_sites_not_new(url):
    why = derive.not_new_reason(PanelSpec(brand="Fakebrand", model="Zeta 14"), url, "Fakebrand Zeta 14", datetime(2026, 12, 27))
    assert why and "看不出發表時間" in why


def test_di016_official_and_news_still_new():
    for url in ("https://www.asus.com/laptops/x/", "https://www.notebookcheck.net/x.html"):
        assert derive.not_new_reason(PanelSpec(brand="ASUS", model="Zenbook 14"), url, "ASUS Zenbook 14", datetime(2026, 12, 27)) is None


def _art(title, i):
    return RawArticle(url=f"https://example.com/{i}", title=title, source="虛構", source_type="official", content="x" * (100 - i),
                      published=datetime.now(timezone.utc))


def test_di090_similar_titles_with_different_model_numbers_kept():
    db = DB(Path(tempfile.mkdtemp()) / "x.sqlite")
    titles = ["Fakebrand Vivobook S14 (M3407) - Tech Specs｜Laptops｜Fakebrand", "Fakebrand Vivobook 15 (X1504) - Tech Specs｜Laptops｜Fakebrand",
              "Fakebrand Vivobook 17 (X1704) - Tech Specs｜Laptops｜Fakebrand", "Fake MacBook Air 13 (M4) review", "Fake MacBook Air 13 (M5) review",
              "Fake MacBook Air 13 (M5) review!"]  # 最後一篇才是轉載
    kept = verify.dedupe_articles([_art(t, i) for i, t in enumerate(titles)], db)
    assert len(kept) == 5
    db.close()


def test_di096_aspect_ratio_swapped_and_macbook_bucket():
    assert derive.aspect_ratio(1600, 2560) == "16:10"
    class R:  # 只要 aspect_ratio 屬性
        def __init__(self, a): self.aspect_ratio = a
    assert analytics._aspect_bucket(R(derive.aspect_ratio(3024, 1964))) == "約 16:10"
    assert analytics._aspect_bucket(R(derive.aspect_ratio(2560, 1664))) == "約 16:10"
    assert analytics._aspect_bucket(R(derive.aspect_ratio(1920, 720))) == "其他"
    assert analytics._aspect_bucket(R("16:10")) == "16:10"
