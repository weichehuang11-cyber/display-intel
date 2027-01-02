"""DI-078、DI-082（12-28 攻擊檢視、裁判確認）：資料庫推不上去要重試並紅燈、週報期別日期用排程那天。只用虛構時間。"""
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from panel_radar import archive, report

ROOT = Path(__file__).resolve().parents[1]
TW = ZoneInfo("Asia/Taipei")


@pytest.mark.parametrize("sent,want", [
    ("2026-11-08T14:00:00+00:00", "2026-11-08"),  # 週日 22:00 台灣
    ("2026-11-08T18:23:00+00:00", "2026-11-08"),  # 週一 02:23 台灣（排程延遲）
    ("2026-12-13T19:52:00+00:00", "2026-12-13"),  # 週一 03:52 台灣
    ("2026-12-20T14:00:00", "2026-12-20"),        # 沒寫時區當 UTC
])
def test_issue_date_uses_slot_day(sent, want):
    assert archive.issue_date(sent) == want


def test_report_subject_date_uses_slot_day():
    assert report._issue_day({}, datetime(2026, 11, 9, 2, 23, tzinfo=TW)).isoformat() == "2026-11-08"
    assert report._issue_day({}, datetime(2026, 11, 8, 22, 0, tzinfo=TW)).isoformat() == "2026-11-08"


@pytest.mark.parametrize("wf", ["collect.yml", "report.yml"])
def test_db_push_retries_and_fails_loudly(wf):
    t = (ROOT / ".github" / "workflows" / wf).read_text(encoding="utf-8")
    step = t.split("- name: 儲存資料庫")[1]
    assert "git pull --rebase -X theirs || true" not in step
    assert "sh .github/scripts/save-db.sh" in step
    assert "ref: main" in t.split("actions/checkout")[1][:200]  # DI-085：排隊或重跑的工作也從最新 main 開始
    sh = (ROOT / ".github" / "scripts" / "save-db.sh").read_text(encoding="utf-8")
    assert "for i in 1 2 3" in sh and "git rebase --abort" in sh and "::error::" in sh and "exit 1" in sh


# ---------------------------------------------------------------- 12-29 交互攻擊後補修（DI-085、DI-082 舊期）
import os
import subprocess

GENV = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid", GIT_COMMITTER_NAME="t",
            GIT_COMMITTER_EMAIL="t@example.invalid", SAVE_DB_SLEEP="0")


def _git(cwd, *a):
    return subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True, text=True, env=GENV).stdout.strip()


@pytest.fixture()
def gh(tmp_path):
    """假的 GitHub：bare origin；job 是 actions/checkout 拉下來的工作目錄（從 main 開始）。"""
    seed = tmp_path / "seed"
    seed.mkdir()
    _git(seed, "init", "-q", "-b", "main")
    (seed / "data").mkdir()
    (seed / "data" / "panel-radar.sqlite").write_bytes(b"DB-0")
    (seed / "src.txt").write_text("code-0")
    _git(seed, "add", "-A")
    _git(seed, "commit", "-qm", "seed")
    origin = tmp_path / "origin.git"
    _git(tmp_path, "clone", "-q", "--bare", str(seed), str(origin))

    def job(name):
        w = tmp_path / name
        _git(tmp_path, "clone", "-q", "--depth", "1", "file://" + str(origin), str(w))
        return w
    return origin, job


def _save(w, msg="data: 虛構"):
    return subprocess.run(["sh", str(ROOT / ".github" / "scripts" / "save-db.sh"), msg, "推不回去"], cwd=w,
                          capture_output=True, text=True, env=GENV, timeout=60)


def _origin_db(origin):
    return subprocess.run(["git", "--git-dir", str(origin), "show", "main:data/panel-radar.sqlite"], capture_output=True).stdout


def test_di085_saves_when_nothing_changed_meanwhile(gh):
    origin, job = gh
    w = job("a")
    (w / "data" / "panel-radar.sqlite").write_bytes(b"DB-A")
    r = _save(w)
    assert r.returncode == 0, r.stdout + r.stderr
    assert _origin_db(origin) == b"DB-A"


def test_di085_refuses_to_overwrite_newer_db(gh):
    """B 從舊版本開始跑；A 先存了新資料庫：B 不能用舊資料算出來的資料庫靜默蓋掉 A 的。"""
    origin, job = gh
    a, b = job("a"), job("b")
    (a / "data" / "panel-radar.sqlite").write_bytes("DB-A 週報已寄出".encode())
    assert _save(a).returncode == 0
    (b / "data" / "panel-radar.sqlite").write_bytes("DB-B 舊資料上的蒐集".encode())
    r = _save(b)
    assert r.returncode == 1 and "::error::" in r.stdout and "別的工作" in r.stdout
    assert _origin_db(origin) == "DB-A 週報已寄出".encode()


def test_di085_rebases_over_code_only_change(gh):
    origin, job = gh
    a, b = job("a"), job("b")
    (a / "src.txt").write_text("code-1")
    _git(a, "commit", "-qam", "code")
    _git(a, "push", "-q", "origin", "HEAD:main")
    (b / "data" / "panel-radar.sqlite").write_bytes(b"DB-B")
    r = _save(b)
    assert r.returncode == 0, r.stdout + r.stderr
    assert _origin_db(origin) == b"DB-B"


def test_di082_old_issue_dates_from_report_subjects(tmp_path):
    """舊的 3 期：期別改成排程那天後，信件主旨上的日期（週一）要對得上、舊網址要轉過去。"""
    import json as _json
    from panel_radar.db import DB
    db = DB(tmp_path / "x.sqlite")
    for fin, subj in (("2026-12-13T19:52:01+00:00", "[面板雷達週報] 2026-12-14｜新機 6"),
                      ("2026-12-20T14:00:04+00:00", "[面板雷達週報] 2026-12-20｜新機 1")):
        db.conn.execute("INSERT INTO runs (stage, started, finished, stats) VALUES (?,?,?,?)",
                        ("report", fin, fin, _json.dumps({"subject": subj}, ensure_ascii=False)))
    assert archive.mail_dates(db) == {"2026-12-13": "2026-12-14"}
    db.close()


def test_di082_old_issue_url_redirects(tmp_path):
    import http.client
    import threading
    from http.server import ThreadingHTTPServer
    from panel_radar import web
    pw = "fake-password-for-tests-0001"
    app = web.App(web.Settings(state_dir=tmp_path / "state", password=pw, cookie_secure=False), {})
    iss = {"sections": {}, "counts": {}, "mail_date": "2026-12-14"}
    app.snap = web.Snapshot(built=web.now_utc(), records={}, rows=[], base_updated={}, events={},
                            issues=[{"date": "2026-12-13", "counts": {}, "mail_date": "2026-12-14"}],
                            issue_by_date={"2026-12-13": iss}, issue_search=[], analysis={}, signals=[], commit="t",
                            data_at="", last_run={}, overlay={}, market=[], issue_alias={"2026-12-14": "2026-12-13"})
    srv = ThreadingHTTPServer(("127.0.0.1", 0), web.make_handler(app))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        tok, _ = app.auth.login(pw, "127.0.0.1")
        c = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=10)
        c.request("GET", "/issue/2026-12-14", headers={"Cookie": "di_s=" + tok})
        r = c.getresponse()
        assert r.status == 301 and r.getheader("Location") == "/issue/2026-12-13"
        r.read()
        c.request("GET", "/issue/2026-12-01", headers={"Cookie": "di_s=" + tok})
        assert c.getresponse().status == 404
    finally:
        srv.shutdown()
