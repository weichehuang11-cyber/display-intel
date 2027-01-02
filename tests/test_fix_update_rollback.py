"""DI-061、DI-069（12-28 攻擊檢視、裁判確認）：一鍵更新留住上一版、連續啟動失敗自動退回、套件裝不起來用舊的、
Dockerfile／compose 改了提醒重 build。只在 tmp_path 建假的 git repo 與假的 python／pip，不連網、不碰 NAS。"""
import os
import subprocess
from pathlib import Path

import pytest

from panel_radar import web

ROOT = Path(__file__).resolve().parents[1]
ENTRY = ROOT / "nas" / "web" / "entry.sh"


def git(cwd, *a):
    return subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True, text=True,
                          env=dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid",
                                   GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid")).stdout.strip()


def commit(repo, name, text):
    (repo / name).parent.mkdir(parents=True, exist_ok=True)
    (repo / name).write_text(text, encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", f"虛構 {name}")
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture()
def repos(tmp_path):
    origin = tmp_path / "origin"
    origin.mkdir()
    git(origin, "init", "-q", "-b", "main")
    a = commit(origin, "src/x.py", "A\n")
    work = tmp_path / "work"
    git(tmp_path, "clone", "-q", str(origin), str(work))
    state = tmp_path / "state"
    state.mkdir()
    return origin, work, state, a


def test_sync_keeps_previous_and_skips_bad_commit(repos):
    origin, work, state, a = repos
    b = commit(origin, "src/x.py", "B\n")
    res = web.git_sync(work, state)
    assert res["changed"] and not res["error"]
    assert git(work, "rev-parse", "refs/keep/previous") == a
    git(work, "cat-file", "-e", a)  # gc 之後上一版還在
    # 模擬 entry.sh 退版：B 壞了、退回 A
    (state / "bad-commit").write_text(b + "\n", encoding="utf-8")
    git(work, "reset", "-q", "--hard", a)
    res = web.git_sync(work, state)
    assert not res["changed"] and "啟動失敗" in res["error"] and git(work, "rev-parse", "HEAD") == a
    # 修好的新版本照常更新，退版紀錄清掉
    (state / "rollback.json").write_text('{"bad": "%s", "to": "%s"}' % (b, a), encoding="utf-8")
    c = commit(origin, "src/x.py", "C\n")
    res = web.git_sync(work, state)
    assert res["changed"] and git(work, "rev-parse", "HEAD") == c
    assert not (state / "bad-commit").exists() and not (state / "rollback.json").exists()


def test_sync_notes_dockerfile_change(repos):
    origin, work, state, a = repos
    commit(origin, "nas/web/docker-compose.yml", "services: {}\n")
    res = web.git_sync(work, state)
    assert "docker-compose.yml" in res.get("note", "") and "--build" in res["note"]


def test_image_outdated(tmp_path, monkeypatch):
    repo, built = tmp_path / "repo", tmp_path / "built"
    (repo / "nas" / "web").mkdir(parents=True)
    built.mkdir()
    for n in ("Dockerfile", "docker-compose.yml"):
        (repo / "nas" / "web" / n).write_text("v1", encoding="utf-8")
        (built / n).write_text("v1", encoding="utf-8")
    monkeypatch.delenv("DI_BUILD_DIR", raising=False)
    assert web.image_outdated(repo) == []  # 不在容器裡不檢查
    monkeypatch.setenv("DI_BUILD_DIR", str(built))
    assert web.image_outdated(repo) == []
    (repo / "nas" / "web" / "Dockerfile").write_text("v2", encoding="utf-8")
    assert web.image_outdated(repo) == ["Dockerfile"]
    assert any("Dockerfile" in n for n in web.startup_notes(repo, tmp_path))


def test_image_outdated_unreadable_built_copy_is_unknown(tmp_path, monkeypatch):
    """映像裡的 Dockerfile 複本讀不到（NAS 上 COPY 保留了 600）不當成過期；repo 檔不見了仍要報。"""
    repo, built = tmp_path / "repo", tmp_path / "built"
    (repo / "nas" / "web").mkdir(parents=True)
    built.mkdir()
    for n in ("Dockerfile", "docker-compose.yml"):
        (repo / "nas" / "web" / n).write_text("v1", encoding="utf-8")
        (built / n).write_text("v1", encoding="utf-8")
    monkeypatch.setenv("DI_BUILD_DIR", str(built))
    real = Path.read_bytes

    def guarded(self):
        if self.parent == built:
            raise PermissionError("Permission denied")
        return real(self)

    monkeypatch.setattr(Path, "read_bytes", guarded)
    assert web.image_outdated(repo) == []
    assert not any("--build" in n for n in web.startup_notes(repo, tmp_path))
    monkeypatch.setattr(Path, "read_bytes", real)
    (repo / "nas" / "web" / "Dockerfile").unlink()
    assert web.image_outdated(repo) == ["Dockerfile"]
    df = (ROOT / "nas" / "web" / "Dockerfile").read_text(encoding="utf-8")
    assert "chmod 0644 /opt/di-build/Dockerfile" in df


def test_startup_notes_rollback_and_pydeps(tmp_path, monkeypatch):
    monkeypatch.delenv("DI_BUILD_DIR", raising=False)
    (tmp_path / "rollback.json").write_text('{"at": "2026-12-28T00:00:00Z", "bad": "bbbbbbbbb", "to": "aaaaaaaaa"}', encoding="utf-8")
    (tmp_path / "pydeps-error").write_text("2026-12-28T00:00:00Z", encoding="utf-8")
    notes = web.startup_notes(tmp_path, tmp_path)
    assert any("bbbbbbb" in n and "退回" in n for n in notes) and any("套件" in n for n in notes)


def _fake_bin(tmp_path, python_ok: bool, pip_ok: bool):
    b = tmp_path / "bin"
    b.mkdir(exist_ok=True)
    (b / "python").write_text(f'#!/bin/sh\necho ran >> "$DI_STATE_DIR/python.log"\nexit {0 if python_ok else 1}\n')
    (b / "pip").write_text(f'#!/bin/sh\nexit {0 if pip_ok else 1}\n')
    for f in ("python", "pip"):
        (b / f).chmod(0o755)
    return b


def run_entry(tmp_path, work, state, python_ok=True, pip_ok=True):
    b = _fake_bin(tmp_path, python_ok, pip_ok)
    env = dict(os.environ, PATH=f"{b}:{os.environ['PATH']}", DI_REPO_DIR=str(work), DI_STATE_DIR=str(state),
               HOME=str(tmp_path / "home"))
    (tmp_path / "home").mkdir(exist_ok=True)
    return subprocess.run(["sh", str(ENTRY)], env=env, capture_output=True, text=True, timeout=60)


def test_entry_rolls_back_after_three_failed_starts(repos, tmp_path):
    origin, work, state, a = repos
    (work / "requirements.txt").write_text("", encoding="utf-8")
    (state / "pydeps").mkdir()
    b = commit(origin, "src/x.py", "B 壞掉\n")
    web.git_sync(work, state)
    (work / "requirements.txt").write_text("", encoding="utf-8")
    for _ in range(2):
        r = run_entry(tmp_path, work, state, python_ok=False)
        assert r.returncode != 0 and git(work, "rev-parse", "HEAD") == b
    r = run_entry(tmp_path, work, state, python_ok=False)
    assert "退回上一版" in r.stdout
    assert git(work, "rev-parse", "HEAD") == a
    assert (state / "bad-commit").read_text().strip() == b and (state / "rollback.json").exists()
    assert (state / "boot-fails").read_text().strip() == "0"


def test_entry_uses_old_pydeps_when_pip_fails(repos, tmp_path):
    origin, work, state, a = repos
    (work / "requirements.txt").write_text("fake-package==1.0\n", encoding="utf-8")
    (state / "pydeps").mkdir()
    (state / "pydeps" / ".hash").write_text("old\n", encoding="utf-8")
    r = run_entry(tmp_path, work, state, pip_ok=False)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "先用上次裝好的套件" in r.stdout and (state / "python.log").exists() and (state / "pydeps-error").exists()


def test_entry_fails_when_pip_fails_without_old_pydeps(repos, tmp_path):
    origin, work, state, a = repos
    (work / "requirements.txt").write_text("fake-package==1.0\n", encoding="utf-8")
    r = run_entry(tmp_path, work, state, pip_ok=False)
    assert r.returncode != 0 and not (state / "python.log").exists()


# ---------------------------------------------------------------- 12-29 交互攻擊後補修（DI-083、DI-069）


@pytest.fixture()
def shallow(tmp_path):
    """和手冊一樣的淺 clone：好版 G（程式＋資料）。"""
    origin = tmp_path / "origin"
    origin.mkdir()
    git(origin, "init", "-q", "-b", "main")
    (origin / "requirements.txt").write_text("", encoding="utf-8")
    commit(origin, "src/app.txt", "GOOD\n")
    g = commit(origin, "data/panel-radar.sqlite", "data-1\n")
    work = tmp_path / "work"
    git(tmp_path, "clone", "-q", "--depth", "1", "file://" + str(origin), str(work))
    state = tmp_path / "state"
    (state / "pydeps").mkdir(parents=True)
    import hashlib
    (state / "pydeps" / ".hash").write_text(hashlib.sha256(b"").hexdigest() + "\n", encoding="utf-8")
    return origin, work, state, g


def test_data_commit_after_bad_code_keeps_good_code_and_updates_data(shallow, tmp_path):
    """DI-083：壞程式 X 之後 Actions 又加資料 commit D：退回的好版 G 不被換掉，只換資料；G 物件 gc 後還在。"""
    origin, work, state, g = shallow
    web.mark_boot_ok(state, work)  # G 健康 60 秒 → refs/keep/good
    x = commit(origin, "src/app.txt", "BROKEN\n")
    assert web.git_sync(work, state)["code_changed"]
    # 啟動失敗三次（假 python 一律失敗），entry.sh 退回 good
    for _ in range(3):
        run_entry(tmp_path, work, state, python_ok=False)
    assert git(work, "rev-parse", "HEAD") == g
    assert (state / "bad-commit").read_text().strip() == x
    commit(origin, "data/panel-radar.sqlite", "data-2\n")  # GitHub 上 main 在壞版上多了資料
    res = web.git_sync(work, state)
    assert not res["error"] and res["changed"] and not res["code_changed"]
    assert git(work, "rev-parse", "HEAD") == g
    assert (work / "src/app.txt").read_text() == "GOOD\n" and (work / "data/panel-radar.sqlite").read_text() == "data-2\n"
    assert "只更新資料" in res["note"]
    again = web.git_sync(work, state)  # 同一個 commit 不重做
    assert not again["changed"] and not again["error"]
    git(work, "cat-file", "-e", g + "^{commit}")
    # 有改程式的新版本才換程式，退版紀錄清掉
    y = commit(origin, "src/app.txt", "FIXED\n")
    res = web.git_sync(work, state)
    assert res["code_changed"] and git(work, "rev-parse", "HEAD") == y
    assert not (state / "bad-commit").exists() and not (state / "data-only.json").exists()


def test_rollback_prefers_known_good_over_previous(shallow, tmp_path):
    """DI-083 情境二：壞版 X 上又來 D，同步把 previous 記成 X；退版要退到 refs/keep/good（G），不是 X。"""
    origin, work, state, g = shallow
    web.mark_boot_ok(state, work)
    commit(origin, "src/app.txt", "BROKEN\n")
    web.git_sync(work, state)
    run_entry(tmp_path, work, state, python_ok=False)
    d = commit(origin, "data/panel-radar.sqlite", "data-2\n")
    web.git_sync(work, state)  # serve() 先同步才建快照：這時 HEAD 是沒啟動成功過的 X，不能記成「上一版」
    assert git(work, "rev-parse", "refs/keep/previous") == g
    git(work, "update-ref", "refs/keep/previous", "HEAD^0")  # 就算 previous 已經是壞的（舊版程式記的），也要退到 good
    run_entry(tmp_path, work, state, python_ok=False)
    r = run_entry(tmp_path, work, state, python_ok=False)
    assert "最近確定能跑" in r.stdout
    assert git(work, "rev-parse", "HEAD") == g and (state / "bad-commit").read_text().strip() == d


def test_config_error_and_requested_restart_do_not_count(tmp_path):
    """DI-083：沒設密碼（serve 回 2）、自己要求的重開，都不算進自動退版的失敗次數。"""
    (tmp_path / "boot-fails").write_text("2\n", encoding="utf-8")
    web.uncount_boot(tmp_path)
    assert (tmp_path / "boot-fails").read_text().strip() == "1"
    web.uncount_boot(tmp_path)
    web.uncount_boot(tmp_path)
    assert (tmp_path / "boot-fails").read_text().strip() == "0"
    (tmp_path / "boot-fails").write_text("2\n", encoding="utf-8")
    web.mark_boot_ok(tmp_path, None)
    assert (tmp_path / "boot-fails").read_text().strip() == "0"


def test_serve_without_password_uncounts(tmp_path, monkeypatch):
    (tmp_path / "boot-fails").write_text("1\n", encoding="utf-8")
    s = web.Settings.from_env()
    s.password, s.state_dir = "", tmp_path
    assert web.serve({}, s) == 2
    assert (tmp_path / "boot-fails").read_text().strip() == "0"


def test_rebuild_note_survives_restart_until_rebuilt(repos, tmp_path, monkeypatch):
    """DI-069：舊映像（沒有 DI_BUILD_DIR）拉到改了 Dockerfile 的版本：重開後的啟動同步不能把提醒蓋掉；
    用新 Dockerfile 重 build（DI_BUILD_DIR 內容一致）後提醒才消失。"""
    origin, work, state, a = repos
    monkeypatch.delenv("DI_BUILD_DIR", raising=False)
    commit(origin, "nas/web/Dockerfile", "FROM x:2\n")
    web.git_sync(work, state)
    again = web.git_sync(work, state)  # 重開後的啟動同步：沒有新 commit
    assert not again["changed"]
    notes = web.startup_notes(work, state)
    assert any("Dockerfile" in n and "--build" in n for n in notes)
    built = tmp_path / "built"
    built.mkdir()
    (built / "Dockerfile").write_bytes((work / "nas/web/Dockerfile").read_bytes())
    (work / "nas/web/docker-compose.yml").parent.mkdir(parents=True, exist_ok=True)
    (built / "docker-compose.yml").write_bytes(b"")
    (work / "nas/web/docker-compose.yml").write_bytes(b"")
    monkeypatch.setenv("DI_BUILD_DIR", str(built))
    assert not any("--build" in n for n in web.startup_notes(work, state))
    assert not (state / web.REBUILD_STATE).exists()


def test_entry_clears_stale_pydeps_error(shallow, tmp_path):
    origin, work, state, g = shallow
    (state / "pydeps-error").write_text("2026-12-28T00:00:00Z", encoding="utf-8")
    r = run_entry(tmp_path, work, state)
    assert r.returncode == 0 and not (state / "pydeps-error").exists()
