"""資安加強（display-intel-0009）：P1-1 網頁更正改開 PR、P1-2 容器非 root 與 .env 不掛進容器、P2 set-token.sh。
全部用假資料、假權杖，不連 GitHub。python -m pytest tests/test_security.py"""

import base64
import json
import os
import shutil
import stat
import subprocess
from pathlib import Path

import httpx
import pytest
import yaml

from display_intel import web

ROOT = Path(__file__).resolve().parents[1]
NAS = ROOT / "nas" / "web"
FAKE_PAT = "github_pat_" + "FAKE" * 6          # 假權杖，只在測試裡用
FAKE_CLASSIC = "ghp_" + "FAKE" * 6
NAME = "web-20261220-120000-abcd.csv"
MAIN_SHA = "a" * 40


def pty_run(cmd, cwd, env, stdin_text):
    """在虛擬終端機裡跑，讓腳本的 stty -echo 能用（一般 pipe 沒有終端機）。"""
    import pty
    import select
    pid, fd = pty.fork()
    if pid == 0:
        os.chdir(cwd)
        os.execvpe(cmd[0], cmd, env)
    out = b""
    os.write(fd, stdin_text.encode())
    while True:
        ready, _, _ = select.select([fd], [], [], 30)
        if not ready:
            os.kill(pid, 9)
            break
        try:
            chunk = os.read(fd, 4096)
        except OSError:
            break
        if not chunk:
            break
        out += chunk
    _, status = os.waitpid(pid, 0)
    code = os.waitstatus_to_exitcode(status)
    return subprocess.CompletedProcess(cmd, code, out.decode("utf-8", "replace"), "")


# ---------------------------------------------------------------- P1-1：分支 + PR
class FakeGitHub:
    def __init__(self, fail=None, ref_422_once=False):
        self.calls = []
        self.fail = fail or {}
        self.ref_422_once = ref_422_once

    def __call__(self, method, url, json=None, timeout=None, headers=None):
        path = url.split("/repos/weichehuang11-cyber/display-intel", 1)[1]
        self.calls.append((method, path, json, headers))
        key = (method, path.split("/corrections/")[0])
        if key in self.fail:
            return httpx.Response(self.fail[key], json={"message": "x"}, request=httpx.Request(method, url))
        req = httpx.Request(method, url)
        if method == "GET" and path == "/git/ref/heads/main":
            return httpx.Response(200, json={"object": {"sha": MAIN_SHA}}, request=req)
        if method == "POST" and path == "/git/refs":
            if self.ref_422_once:
                self.ref_422_once = False
                return httpx.Response(422, json={}, request=req)
            return httpx.Response(201, json={"ref": json["ref"]}, request=req)
        if method == "PUT" and path.startswith("/contents/corrections/"):
            return httpx.Response(201, json={"commit": {"sha": "b" * 40}}, request=req)
        if method == "POST" and path == "/pulls":
            return httpx.Response(201, json={"number": 42, "html_url": "https://github.com/example/pull/42"}, request=req)
        return httpx.Response(500, json={}, request=req)


def settings(token=FAKE_PAT):
    return web.Settings(github_token=token)


def test_push_creates_branch_and_pull_request_not_main(monkeypatch):
    gh = FakeGitHub()
    monkeypatch.setattr(httpx, "request", gh)
    res = web.push_to_github(settings(), NAME, "品牌,機型\n", "Acme Foo 14")
    assert res["ok"], res
    assert res["branch"] == "corrections/web-20261220-120000-abcd"
    assert res["pr"] == 42 and res["commit"] == "bbbbbbb"
    seq = [(m, p) for m, p, _, _ in gh.calls]
    assert seq == [("GET", "/git/ref/heads/main"), ("POST", "/git/refs"),
                   ("PUT", f"/contents/corrections/{NAME}"), ("POST", "/pulls")]
    ref_body = gh.calls[1][2]
    assert ref_body == {"ref": "refs/heads/corrections/web-20261220-120000-abcd", "sha": MAIN_SHA}
    put_body = gh.calls[2][2]
    assert put_body["branch"] == res["branch"] and put_body["branch"] != "main"
    assert base64.b64decode(put_body["content"]).decode("utf-8").startswith("\ufeff品牌")
    pr_body = gh.calls[3][2]
    assert pr_body["base"] == "main" and pr_body["head"] == res["branch"]
    assert all(c[3]["Authorization"] == f"Bearer {FAKE_PAT}" for c in gh.calls)
    # 沒有任何寫入是對 main
    assert not any(m in ("PUT", "PATCH", "POST") and p.endswith("/heads/main") for m, p, _, _ in gh.calls)


def test_push_branch_name_collision_retries_once(monkeypatch):
    gh = FakeGitHub(ref_422_once=True)
    monkeypatch.setattr(httpx, "request", gh)
    res = web.push_to_github(settings(), NAME, "x", "L")
    assert res["ok"] and res["branch"].startswith("corrections/web-20261220-120000-abcd-")
    assert sum(1 for m, p, _, _ in gh.calls if (m, p) == ("POST", "/git/refs")) == 2


@pytest.mark.parametrize("step,status,word", [
    (("POST", "/git/refs"), 403, "建立分支失敗"),
    (("PUT", "/contents"), 404, "寫入分支失敗"),
    (("POST", "/pulls"), 403, "開 Pull Request失敗"),
    (("GET", "/git/ref/heads/main"), 401, "讀取 main失敗"),
])
def test_push_failures_do_not_report_success(monkeypatch, step, status, word):
    gh = FakeGitHub(fail={step: status})
    monkeypatch.setattr(httpx, "request", gh)
    res = web.push_to_github(settings(), NAME, "x", "L")
    assert not res["ok"] and word in res["error"]
    if step[0] == "POST" and step[1] == "/pulls":
        assert "corrections/web-" in res["error"]      # 告訴使用者分支留在哪


def test_push_rejects_classic_token_and_bad_filename(monkeypatch):
    gh = FakeGitHub()
    monkeypatch.setattr(httpx, "request", gh)
    res = web.push_to_github(settings(FAKE_CLASSIC), NAME, "x", "L")
    assert not res["ok"] and "fine-grained" in res["error"]
    res = web.push_to_github(settings(), "../../main.csv", "x", "L")
    assert not res["ok"] and "檔名" in res["error"]
    assert gh.calls == []
    res = web.push_to_github(settings(""), NAME, "x", "L")
    assert not res["ok"] and "WEB_GITHUB_TOKEN" in res["error"]


def test_docs_describe_pr_mode_and_token_scopes():
    for f in ["docs/NAS網頁版安裝.md", "nas/web/set-token.sh", "CLAUDE.md"]:
        s = (ROOT / f).read_text(encoding="utf-8")
        assert "Pull requests: Read and write" in s or "Pull requests 讀寫" in s, f
        assert "corrections/web-" in s, f
    d = (ROOT / "docs/NAS網頁版安裝.md").read_text(encoding="utf-8")
    assert "Require a pull request before merging" in d and "手動合併" in d


# ---------------------------------------------------------------- P1-2：容器設定
def compose():
    return yaml.safe_load((NAS / "docker-compose.yml").read_text(encoding="utf-8"))["services"]["web"]


def test_container_runs_as_non_root():
    svc = compose()
    assert svc.get("user") == "10001:10001"
    df = (NAS / "Dockerfile").read_text(encoding="utf-8")
    users = [l.split()[1] for l in df.splitlines() if l.strip().startswith("USER ")]
    assert users and users[-1] == "10001:10001"
    assert "--uid 10001" in df
    assert "no-new-privileges:true" in (svc.get("security_opt") or [])


def host_dir(mount: str) -> str:
    src = mount.split(":")[0]
    return os.path.normpath(os.path.join("repo/nas/web", src))


def test_env_file_outside_container_mounts():
    svc = compose()
    env_file = svc["env_file"]
    env_file = env_file if isinstance(env_file, str) else env_file[0]
    env_dir = os.path.dirname(host_dir(env_file))
    assert env_dir == "web-secrets"
    mounts = [host_dir(v) for v in svc["volumes"]]
    assert sorted(mounts) == ["repo", "web-state"]
    for m in mounts:
        # 掛進去的資料夾不能包含 .env 所在的資料夾，也不能是它的上層
        assert not (env_dir == m or env_dir.startswith(m + "/")), (m, env_dir)
    targets = [v.split(":")[1] for v in svc["volumes"]]
    assert "/state" in targets and "/repo" in targets
    assert svc["ports"] == ["127.0.0.1:8792:8792"]


def make_fake_base(tmp_path, old_env=False):
    base = tmp_path / "display-intel"
    web_dir = base / "repo" / "nas" / "web"
    shutil.copytree(NAS, web_dir)
    (base / "web-state").mkdir()
    if old_env:
        (base / "web-state" / ".env").write_text("WEB_PASSWORD=fake-password-123\nWEB_SYNC_HOURS=2\n", encoding="utf-8")
    binp = tmp_path / "bin"
    binp.mkdir()
    log = tmp_path / "docker.log"
    (binp / "docker").write_text(f'#!/bin/sh\necho "$@" >> "{log}"\ncase "$1" in ps) echo other;; esac\nexit 0\n')
    (binp / "docker").chmod(0o755)
    (binp / "curl").write_text('#!/bin/sh\necho "{}"\n')
    (binp / "curl").chmod(0o755)
    return base, web_dir, binp, log


def run_setup(web_dir, binp, base):
    env = dict(os.environ, PATH=f"{binp}:{os.environ['PATH']}", DI_SETUP_TEST="1")
    # 模擬文件寫法：先 cd 進 nas/web，再用相對路徑執行
    return pty_run(['sh', '-c', 'cd "$1" && sh setup.sh', 'sh', str(web_dir)], web_dir, env,
                   "fake-password-123\nfake-password-123\n")


def mode(p):
    return stat.S_IMODE(p.stat().st_mode)


def test_setup_fresh_puts_env_in_web_secrets(tmp_path):
    base, web_dir, binp, log = make_fake_base(tmp_path)
    r = run_setup(web_dir, binp, base)
    assert r.returncode == 0, r.stdout + r.stderr
    env = base / "web-secrets" / ".env"
    assert env.is_file() and "WEB_PASSWORD=fake-password-123" in env.read_text()
    assert not (base / "web-state" / ".env").exists()
    assert mode(env) == 0o600 and mode(base / "web-secrets") == 0o700
    assert "compose up -d --build" in log.read_text()


def test_setup_migrates_old_env_from_web_state(tmp_path):
    base, web_dir, binp, log = make_fake_base(tmp_path, old_env=True)
    r = run_setup(web_dir, binp, base)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "已把 .env 從 web-state/ 搬到 web-secrets/" in r.stdout
    assert not (base / "web-state" / ".env").exists()
    assert (base / "web-secrets" / ".env").read_text().startswith("WEB_PASSWORD=fake-password-123")
    assert mode(base / "web-secrets" / ".env") == 0o600


def test_setup_refuses_when_both_env_exist(tmp_path):
    base, web_dir, binp, log = make_fake_base(tmp_path, old_env=True)
    (base / "web-secrets").mkdir()
    (base / "web-secrets" / ".env").write_text("WEB_PASSWORD=another-fake\n", encoding="utf-8")
    r = run_setup(web_dir, binp, base)
    assert r.returncode != 0 and "都存在" in r.stdout
    assert (base / "web-state" / ".env").exists()
    assert not log.exists() or "compose" not in log.read_text()


def test_backup_docs_exclude_env_and_sessions():
    d = (ROOT / "docs/NAS網頁版安裝.md").read_text(encoding="utf-8")
    backup = d.split("## 備份", 1)[1]
    assert "sessions.json" in backup and "web-secrets" in backup and "不要備份" in backup
    gi = (ROOT / ".gitignore").read_text().splitlines()
    assert "web-secrets/" in gi


# ---------------------------------------------------------------- P2：set-token.sh
def run_set_token(tmp_path, token, where="web-secrets", args=()):
    base = tmp_path / "display-intel"
    web_dir = base / "repo" / "nas" / "web"
    if not web_dir.exists():
        shutil.copytree(NAS, web_dir)
    (base / where).mkdir(exist_ok=True)
    envf = base / where / ".env"
    if not envf.exists():
        envf.write_text("WEB_PASSWORD=fake-password-123\nWEB_SYNC_HOURS=2\n", encoding="utf-8")
    binp = tmp_path / "bin"
    binp.mkdir(exist_ok=True)
    (binp / "docker").write_text("#!/bin/sh\nexit 0\n")
    (binp / "docker").chmod(0o755)
    env = dict(os.environ, PATH=f"{binp}:{os.environ['PATH']}")
    old = os.umask(0o022)
    try:
        r = pty_run(["sh", "set-token.sh", *args], web_dir, env, token + "\n")
    finally:
        os.umask(old)
    return base, envf, r


def test_set_token_accepts_fine_grained(tmp_path):
    base, envf, r = run_set_token(tmp_path, FAKE_PAT)
    assert r.returncode == 0, r.stdout + r.stderr
    s = envf.read_text()
    assert f"WEB_GITHUB_TOKEN={FAKE_PAT}" in s and "WEB_PASSWORD=fake-password-123" in s
    assert mode(envf) == 0o600
    assert not (envf.parent / ".env.new").exists()


def test_set_token_rejects_classic_and_other(tmp_path):
    for bad in [FAKE_CLASSIC, "not-a-token", ""]:
        base, envf, r = run_set_token(tmp_path, bad)
        assert r.returncode != 0, bad
        assert "WEB_GITHUB_TOKEN" not in envf.read_text()
        assert not (envf.parent / ".env.new").exists()
    _, _, r = run_set_token(tmp_path, FAKE_CLASSIC)
    assert "classic" in r.stdout


def test_set_token_does_not_fall_back_to_old_web_state_env(tmp_path):
    # 只有舊位置 web-state/.env：要失敗，而且不改舊檔
    base, envf, r = run_set_token(tmp_path, FAKE_PAT, where="web-state")
    assert r.returncode != 0
    assert "web-secrets" in r.stdout and "setup.sh" in r.stdout
    assert envf.read_text() == "WEB_PASSWORD=fake-password-123\nWEB_SYNC_HOURS=2\n"
    assert not (base / "web-secrets").exists()
    base, envf, r = run_set_token(tmp_path, "", where="web-state", args=("--remove",))
    assert r.returncode != 0
    assert envf.read_text() == "WEB_PASSWORD=fake-password-123\nWEB_SYNC_HOURS=2\n"


def test_set_token_remove_in_new_location(tmp_path):
    base, envf, r = run_set_token(tmp_path, FAKE_PAT)
    assert r.returncode == 0
    base, envf, r = run_set_token(tmp_path, "", args=("--remove",))
    assert r.returncode == 0 and "WEB_GITHUB_TOKEN" not in envf.read_text()
    assert "WEB_PASSWORD=fake-password-123" in envf.read_text()


def test_set_token_fails_when_not_set_up(tmp_path):
    base = tmp_path / "display-intel"
    web_dir = base / "repo" / "nas" / "web"
    shutil.copytree(NAS, web_dir)
    binp = tmp_path / "bin"
    binp.mkdir()
    (binp / "docker").write_text("#!/bin/sh\nexit 0\n")
    (binp / "docker").chmod(0o755)
    r = pty_run(["sh", "set-token.sh"], web_dir, dict(os.environ, PATH=f"{binp}:{os.environ['PATH']}"), FAKE_PAT + "\n")
    assert r.returncode != 0 and "setup.sh" in r.stdout
    assert not (base / "web-secrets").exists() and not (base / "web-state").exists()


def test_set_token_rejects_symlinked_secrets(tmp_path):
    base = tmp_path / "display-intel"
    web_dir = base / "repo" / "nas" / "web"
    shutil.copytree(NAS, web_dir)
    other = tmp_path / "other"
    other.mkdir()
    (other / ".env").write_text("WEB_PASSWORD=fake-password-123\n", encoding="utf-8")
    (base / "web-secrets").symlink_to(other, target_is_directory=True)
    binp = tmp_path / "bin"
    binp.mkdir()
    (binp / "docker").write_text("#!/bin/sh\nexit 0\n")
    (binp / "docker").chmod(0o755)
    r = pty_run(["sh", "set-token.sh"], web_dir, dict(os.environ, PATH=f"{binp}:{os.environ['PATH']}"), FAKE_PAT + "\n")
    assert r.returncode != 0 and "符號連結" in r.stdout
    assert "WEB_GITHUB_TOKEN" not in (other / ".env").read_text()


def test_set_token_script_has_umask_and_trap():
    s = (NAS / "set-token.sh").read_text(encoding="utf-8")
    lines = s.splitlines()
    um = next(i for i, l in enumerate(lines) if l.strip() == "umask 077")
    tmp = next(i for i, l in enumerate(lines) if '.new"' in l and "grep" in l)
    assert um < tmp
    assert "trap 'stty echo 2>/dev/null || true' EXIT INT TERM" in s
    trap = next(i for i, l in enumerate(lines) if l.strip().startswith("trap "))
    off = next(i for i, l in enumerate(lines) if "stty -echo" in l)
    assert trap < off
    assert "ghp_*|github_pat_*" not in s and "github_pat_*|ghp_*" not in s


def test_set_token_temp_file_is_private_even_with_open_umask(tmp_path):
    # 在寫入途中觀察暫存檔權限：用假 grep 包住，記錄 .env.new 的權限
    base = tmp_path / "display-intel"
    web_dir = base / "repo" / "nas" / "web"
    shutil.copytree(NAS, web_dir)
    (base / "web-secrets").mkdir()
    (base / "web-secrets/.env").write_text("WEB_PASSWORD=fake-password-123\n", encoding="utf-8")
    binp = tmp_path / "bin"
    binp.mkdir()
    seen = tmp_path / "mode.txt"
    real_grep = shutil.which("grep")
    (binp / "grep").write_text(f'#!/bin/sh\n"{real_grep}" "$@"\nstat -c %a "{base}/web-secrets/.env.new" >> "{seen}" 2>/dev/null || true\n')
    (binp / "grep").chmod(0o755)
    (binp / "docker").write_text("#!/bin/sh\nexit 0\n")
    (binp / "docker").chmod(0o755)
    old = os.umask(0o000)
    try:
        r = pty_run(["sh", "set-token.sh"], web_dir, dict(os.environ, PATH=f"{binp}:{os.environ['PATH']}"), FAKE_PAT + "\n")
    finally:
        os.umask(old)
    assert r.returncode == 0, r.stdout + r.stderr
    assert seen.read_text().strip() == "600"


# ---------------------------------------------------------------- 0010：setup.sh 符號連結檢查
@pytest.mark.parametrize("which", ["web-state", "web-secrets", "web-state/.env", "web-secrets/.env", "repo"])
def test_setup_rejects_symlinks(tmp_path, which):
    base, web_dir, binp, log = make_fake_base(tmp_path, old_env=(which != "web-state/.env"))
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / ".env").write_text("WEB_PASSWORD=outside-fake-pw\n", encoding="utf-8")
    target = base / which
    if which == "repo":
        real = tmp_path / "repo-real"
        (base / "repo").rename(real)
        (base / "repo").symlink_to(real, target_is_directory=True)
        web_dir = base / "repo" / "nas" / "web"
    elif which.endswith(".env"):
        if target.exists() or target.is_symlink():
            target.unlink()
        target.parent.mkdir(exist_ok=True)
        target.symlink_to(outside / ".env")
    else:
        if target.exists():
            shutil.rmtree(target)
        target.symlink_to(outside, target_is_directory=True)
    r = run_setup(web_dir, binp, base)
    assert r.returncode != 0, r.stdout
    assert "符號連結" in r.stdout
    assert (outside / ".env").read_text() == "WEB_PASSWORD=outside-fake-pw\n"
    assert not log.exists() or "compose" not in log.read_text()
    if which == "web-state/.env":
        assert not (base / "web-secrets" / ".env").exists() or (base / "web-secrets").is_symlink()


def test_setup_test_switch_comment_mentions_sudo():
    s = (NAS / "setup.sh").read_text(encoding="utf-8")
    line = next(l for l in s.splitlines() if "DI_SETUP_TEST" in l)
    assert "sudo" in line and "沒有作用" in line
    assert '[ "$(id -u)" != 0 ]' in line


def test_setup_symlink_checks_before_mkdir_and_move():
    lines = (NAS / "setup.sh").read_text(encoding="utf-8").splitlines()
    chk = next(i for i, l in enumerate(lines) if l.strip().startswith("for P in") and "-L" in "\n".join(lines[i:i + 3]))
    mk = next(i for i, l in enumerate(lines) if l.startswith("mkdir -p"))
    mv = next(i for i, l in enumerate(lines) if l.strip().startswith('mv "$STATE/.env"'))
    ch = next(i for i, l in enumerate(lines) if "chown -R" in l)
    assert chk < mk < mv and chk < ch


# ---------------------------------------------------------------- 0010：分支保護文件寫法
def test_branch_protection_wording_is_complete_and_conditional():
    for f in ["docs/NAS網頁版安裝.md", "nas/web/set-token.sh"]:
        t = (ROOT / f).read_text(encoding="utf-8")
        for need in ["Require a pull request before merging", "Require approvals", "Do not allow bypassing",
                     "force push", "Allow deletions"]:
            assert need in t, (f, need)
        assert "這樣就算權杖外洩，也不能直接改" not in t, f
        assert "才會擋住" in t, f
