"""DI-060、DI-066、DI-080、DI-081（12-28 攻擊檢視、裁判確認）：世代記號、吋的寫法、key 搬家紀錄、官方網域比對。
全部用虛構資料。"""
from datetime import datetime, timedelta, timezone

import pytest

from display_intel import derive, enrich, verify, web
from display_intel.db import DB
from display_intel.schema import Confidence, PanelRecord, PanelSpec, RawArticle


def art(title, url):
    return RawArticle(url=url, title=title, source="虛構來源", source_type="media", content="",
                      published=datetime.now(timezone.utc))


@pytest.mark.parametrize("a,b", [
    (PanelSpec(brand="Apple", model="MacBook Air 13 (M4)", size_inch=13.6), PanelSpec(brand="Apple", model="MacBook Air 13 (M5)", size_inch=13.6)),
    (PanelSpec(brand="Dell", model="XPS 13 (9340)", size_inch=13.4), PanelSpec(brand="Dell", model="XPS 13 (9350)", size_inch=13.4)),
    (PanelSpec(brand="Microsoft", model="Surface Pro (10th Edition)", size_inch=13), PanelSpec(brand="Microsoft", model="Surface Pro (11th Edition)", size_inch=13)),
    (PanelSpec(brand="Lenovo", model="ThinkPad X1 Carbon (12th Gen)", size_inch=14), PanelSpec(brand="Lenovo", model="ThinkPad X1 Carbon (13th Gen)", size_inch=14)),
])
def test_bracket_generation_not_merged(a, b):
    assert derive.different_generation(a, b)
    assert not verify.compatible(a, b)


@pytest.mark.parametrize("a,b", [
    # 一邊沒寫世代＝不知道，照舊當作相容
    (PanelSpec(brand="Apple", model="MacBook Air 13 (M4)", size_inch=13.6), PanelSpec(brand="Apple", model="MacBook Air 13", size_inch=13.6)),
    # 處理器欄和名稱講的是同一顆
    (PanelSpec(brand="Apple", model="MacBook Air 13 (M4)", size_inch=13.6), PanelSpec(brand="Apple", model="MacBook Air 13", cpu_platform="Apple M4", size_inch=13.6)),
    # Dell 的年份不是型號數字
    (PanelSpec(brand="Dell", model="XPS 13 (2024)", size_inch=13.4), PanelSpec(brand="Dell", model="XPS 13", size_inch=13.4)),
    # 不是 Apple 的 M 字不當晶片
    (PanelSpec(brand="ASUS", model="Zenbook S 14 (M5406)", size_inch=14), PanelSpec(brand="ASUS", model="Zenbook S 14", size_inch=14)),
])
def test_same_generation_still_merged(a, b):
    assert not derive.different_generation(a, b)
    assert verify.compatible(a, b)


def test_second_generation_is_new_not_update(tmp_path):
    db = DB(tmp_path / "intel.sqlite")
    e1 = verify.merge_panel(db, PanelSpec(brand="Apple", model="MacBook Air 13 (M4)", size_inch=13.6), Confidence.C,
                            art("虛構 M4", "https://fake-media.example/m4"), [])
    e2 = verify.merge_panel(db, PanelSpec(brand="Apple", model="MacBook Air 13 (M5)", size_inch=13.6), Confidence.B,
                            art("虛構 M5", "https://fake-media.example/m5"), [])
    assert e1.kind == "new" and e2.kind == "new"
    assert e2.record.key.endswith("|capple-m5") and e2.record.key != e1.record.key
    assert db.get_panel(e1.record.key).spec.model == "MacBook Air 13 (M4)"  # 舊一代沒被蓋掉


@pytest.mark.parametrize("m", ['MacBook Air 15"', "MacBook Air 15 inch", "MacBook Air 15-inch", "MacBook Air 15吋", "MacBook Air 15″"])
def test_inch_marks_same_key(m):
    base = PanelSpec(brand="Apple", model="MacBook Air 15", size_inch=15.3)
    assert verify.panel_key(PanelSpec(brand="Apple", model=m, size_inch=15.3)) == verify.panel_key(base)


def test_two_in_one_untouched():
    assert verify.model_norm(PanelSpec(brand="HP", model="Envy x360 2-in-1 14")) == "envyx3602in114"


def _rec(key, model, size=15.3):
    at = datetime.now(timezone.utc) - timedelta(days=3)
    return PanelRecord(key=key, spec=PanelSpec(brand="Apple", model=model, size_inch=size), confidence=Confidence.C,
                       source_url=f"https://fake-media.example/{abs(hash(key))}", source_name="虛構來源",
                       first_seen=at, last_updated=at)


def _snap(recs, moves=None):
    return web.Snapshot(built=web.now_utc(), records={r.key: r for r in recs}, rows=[web.model_row(r) for r in recs],
                        base_updated={}, events={}, issues=[], issue_by_date={}, issue_search=[], analysis={}, signals=[],
                        commit="test", data_at="", last_run={}, overlay={}, market=[], moves=moves or {})


def test_consolidate_records_moves_and_notes_follow(tmp_path):
    db = DB(tmp_path / "intel.sqlite")
    old = _rec('apple|macbookair15"|15.3|?|?', 'MacBook Air 15"')
    keep = _rec("apple|macbookair15inch|15.3|?|?", "MacBook Air 15 inch").model_copy(update={"confidence": Confidence.B})
    db.put_panel(old)
    db.put_panel(keep)
    assert verify.consolidate(db) == 1
    moves = db.key_moves()
    assert moves == {old.key: keep.key}
    # 再搬一次：之前搬到 keep 的，一起改指新的那筆
    db.record_move(keep.key, "apple|macbookair15|15.3|?|?")
    assert db.key_moves()[old.key] == "apple|macbookair15|15.3|?|?"

    snap = _snap([keep], {old.key: keep.key})
    assert web.resolve_key(snap, old.key) == [keep.key]
    st = web.State(tmp_path / "state")
    st.note_update("model", old.key, "Apple MacBook Air 15", "save", {"note": "虛構筆記", "tags": "甲"})
    assert st.migrate_model_notes(snap) == 1
    n = st.notes()
    assert web.note_key("model", keep.key) in n and web.note_key("model", old.key) not in n
    assert n[web.note_key("model", keep.key)]["note"] == "虛構筆記"
    assert st.migrate_model_notes(snap) == 0  # 第二次不再動


def test_notes_not_moved_over_existing_note(tmp_path):
    keep = _rec("apple|macbookair15|15.3|?|?", "MacBook Air 15")
    snap = _snap([keep], {"apple|old|15.3|?|?": keep.key})
    st = web.State(tmp_path / "state")
    st.note_update("model", "apple|old|15.3|?|?", "舊", "save", {"note": "舊筆記"})
    st.note_update("model", keep.key, "新", "save", {"note": "新筆記"})
    assert st.migrate_model_notes(snap) == 0
    assert len(st.notes()) == 2


def test_resolve_key_ignores_inch_marks_without_moves():
    keep = _rec("apple|macbookair15|15.3|?|?", "MacBook Air 15")
    assert web.resolve_key(_snap([keep]), 'apple|macbookair15"|15.3|?|?') == [keep.key]
    assert web.resolve_key(_snap([keep]), "apple|macbookair15inch|15.3|?|?") == [keep.key]


@pytest.mark.parametrize("url,brand,want", [
    ("https://www.hp.com/fake-spec", "HP", "official"),
    ("https://support.hp.com/fake-spec", "HP", "official"),
    ("https://fakehp.com/fake-spec", "HP", "media"),
    ("https://h30434.www3.hp.com/t5/fake", "HP", "media"),
    ("https://www.myapple.com/fake", "Apple", "media"),
    ("https://shop.notasus.com/fake", "ASUS", "media"),
    ("https://community.frame.work/t/fake", "Framework", "media"),
    ("https://frame.work/fake-spec", "Framework", "official"),
    ("https://randomblog.example/zenbook-14-review-coupon", "ASUS", "media"),
    ("https://www.notebookcheck.net/fake-review", "ASUS", "review"),
    ("https://fake-notebookcheck.net/x", "ASUS", "media"),
])
def test_source_type_domain_match(url, brand, want):
    assert enrich.source_type_for(url, "Fake Review", brand) == want
