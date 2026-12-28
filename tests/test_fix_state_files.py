"""DI-067、DI-076（12-28 攻擊檢視、裁判確認）：狀態檔讀壞時不整份蓋掉、寫入前留備份、筆記到上限擋下來不默默刪。
只用虛構資料，tmp_path 裡的狀態檔。"""
import json

import pytest

from display_intel import web


@pytest.fixture(autouse=True)
def _clear_broken():
    web._BROKEN.clear()
    yield
    web._BROKEN.clear()


def test_broken_notes_file_is_not_overwritten(tmp_path):
    st = web.State(tmp_path)
    st.note_update("tech", "虛構技術甲", "虛構技術甲", "save", {"note": "一"})
    st.note_update("tech", "虛構技術乙", "虛構技術乙", "save", {"note": "二"})
    raw = st.notes_path.read_text(encoding="utf-8")
    st.notes_path.write_text(raw[:-3] + ",,", encoding="utf-8")  # 手動編輯打錯
    broken = st.notes_path.read_text(encoding="utf-8")
    assert st.notes() == {}
    with pytest.raises(web.StateFileBroken):
        st.note_update("tech", "虛構技術丙", "虛構技術丙", "save", {"note": "三"})
    assert st.notes_path.read_text(encoding="utf-8") == broken  # 原檔沒被蓋掉
    assert list(tmp_path.glob("notes.json.broken-*"))  # 另存一份
    assert "notes.json" in web.broken_state_files()
    # 修好以後就能寫
    st.notes_path.write_text(raw, encoding="utf-8")
    st.note_update("tech", "虛構技術丙", "虛構技術丙", "save", {"note": "三"})
    assert len(st.notes()) == 3 and "notes.json" not in web.broken_state_files()


def test_broken_pending_file_refuses_write(tmp_path):
    st = web.State(tmp_path)
    st.save_pending([{"csv": "web-fake.csv", "status": "pushed", "pr": 12}])
    st.pending_path.write_text("[{", encoding="utf-8")
    assert st.pending() == []
    with pytest.raises(web.StateFileBroken):
        st.save_pending([])
    assert st.pending_path.read_text(encoding="utf-8") == "[{"


def test_backup_kept_before_write(tmp_path):
    st = web.State(tmp_path)
    st.note_update("tech", "虛構甲", "虛構甲", "save", {"note": "一"})
    st.note_update("tech", "虛構乙", "虛構乙", "save", {"note": "二"})
    bak = json.loads((tmp_path / "notes.json.bak").read_text(encoding="utf-8"))
    assert len(bak) == 1  # 第二次寫入前的那一份


def test_seen_and_sessions_stay_lenient(tmp_path):
    st = web.State(tmp_path)
    st.seen_path.write_text("{bad", encoding="utf-8")
    assert st.seen()["items"] == {}  # 已看紀錄壞了就重來，不擋
    auth = web.Auth("a-fake-password-16ch", st, secure=False)
    auth.path.write_text("{bad", encoding="utf-8")
    tok, err = auth.login("a-fake-password-16ch", "127.0.0.1")
    assert tok and not err  # 登入檔壞了也能登入


def test_notes_cap_refuses_instead_of_silent_delete(tmp_path, monkeypatch):
    monkeypatch.setattr(web, "NOTES_MAX", 3)
    st = web.State(tmp_path)
    for i in range(3):
        st.note_update("tech", f"虛構{i}", f"虛構{i}", "save", {"note": str(i)})
    with pytest.raises(ValueError, match="上限"):
        st.note_update("tech", "虛構3", "虛構3", "save", {"note": "3"})
    assert len(st.notes()) == 3 and web.note_key("tech", "虛構0") in st.notes()
    st.note_update("tech", "虛構0", "虛構0", "save", {"note": "改舊的可以"})  # 改既有的照常
    assert st.notes()[web.note_key("tech", "虛構0")]["note"] == "改舊的可以"


def test_status_page_lists_broken_files(tmp_path):
    app = web.App(web.Settings(state_dir=tmp_path / "state", password="a-fake-password-16ch", cookie_secure=False), {})
    app.state.notes_path.write_text("{bad", encoding="utf-8")
    app.state.notes()
    app.snap = web.Snapshot(built=web.now_utc(), records={}, rows=[], base_updated={}, events={}, issues=[], issue_by_date={},
                            issue_search=[], analysis={}, signals=[], commit="test", data_at="", last_run={}, overlay={}, market=[])
    page = app.render("status.html", external=False, client={}, broken_files=web.broken_state_files(), version="t").decode()
    assert "壞掉的狀態檔" in page and "notes.json" in page
