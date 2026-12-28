"""DI-061、DI-069（12-28 攻擊檢視、裁判確認）：一鍵更新留住上一版、連續啟動失敗自動退回、套件裝不起來用舊的、
Dockerfile／compose 改了提醒重 build。只在 tmp_path 建假的 git repo 與假的 python／pip，不連網、不碰 NAS。"""
import os
import subprocess
from pathlib import Path

import pytest

from display_intel import web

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
