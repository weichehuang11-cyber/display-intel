"""Phase A 改名：舊套件名稱、舊資料庫檔名、舊信件主旨。不需網路與金鑰。"""
from __future__ import annotations

import os
import subprocess
import sys
import warnings
from pathlib import Path

from panel_radar.config import resolve_database

ROOT = Path(__file__).resolve().parents[1]


def test_old_package_import_warns_and_reexports():
    sys.modules.pop("display_intel", None)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", DeprecationWarning)
        import display_intel
        from display_intel.schema import Confidence
        from display_intel import web
    assert any(issubclass(w.category, DeprecationWarning) and "panel_radar" in str(w.message) for w in caught)
    assert display_intel.web is web
    assert Confidence.A


def test_old_module_cli_still_runs():
    env = dict(os.environ, PYTHONPATH=str(ROOT / "src"))
    r = subprocess.run([sys.executable, "-m", "display_intel", "-h"], capture_output=True, text=True, env=env, timeout=30)
    assert r.returncode == 0, r.stderr
    assert "panel_radar" in r.stdout or "collect" in r.stdout


def test_new_module_cli_runs():
    env = dict(os.environ, PYTHONPATH=str(ROOT / "src"))
    r = subprocess.run([sys.executable, "-m", "panel_radar", "-h"], capture_output=True, text=True, env=env, timeout=30)
    assert r.returncode == 0, r.stderr
    assert "collect" in r.stdout


def test_db_fallback_renames_old_file(tmp_path):
    old = tmp_path / "intel.sqlite"
    old.write_bytes(b"OLD-DB")
    (tmp_path / "intel.sqlite-wal").write_bytes(b"WAL")
    got = resolve_database(tmp_path / "panel-radar.sqlite")
    assert got == tmp_path / "panel-radar.sqlite"
    assert got.read_bytes() == b"OLD-DB"
    assert not old.exists()
    assert (tmp_path / "panel-radar.sqlite-wal").read_bytes() == b"WAL"


def test_db_fallback_uses_old_name_in_config(tmp_path):
    new = tmp_path / "panel-radar.sqlite"
    new.write_bytes(b"NEW-DB")
    got = resolve_database(tmp_path / "intel.sqlite")
    assert got == new and got.read_bytes() == b"NEW-DB"


def test_db_fallback_keeps_old_file_when_rename_fails(tmp_path, monkeypatch):
    old = tmp_path / "intel.sqlite"
    old.write_bytes(b"OLD-DB")

    def boom(self, target):
        raise OSError("permission denied")

    monkeypatch.setattr(Path, "rename", boom)
    got = resolve_database(tmp_path / "panel-radar.sqlite")
    assert got == old and got.read_bytes() == b"OLD-DB"


def _mail(sender, subject, attach_name, data):
    from email.message import EmailMessage
    from email.utils import parseaddr
    m = EmailMessage()
    m["From"], m["Subject"] = sender, subject
    addr = parseaddr(sender)[1].lower()
    domain = addr.split("@", 1)[-1] if "@" in addr else "example.com"
    m["Authentication-Results"] = (
        f"mx.google.com; dkim=pass header.d={domain}; spf=pass smtp.mailfrom={addr}; dmarc=pass header.from={domain}"
    )
    m.set_content("請看附件")
    m.add_attachment(data, maintype="application", subtype="octet-stream", filename=attach_name)
    return m.as_bytes()


class _FakeIMAP:
    def __init__(self, msgs):
        self.msgs, self.seen = msgs, set()

    def __call__(self, host):
        return self

    def login(self, u, p): pass
    def select(self, box): return "OK", [b"1"]
    def search(self, *a): return "OK", [" ".join(str(i + 1) for i in range(len(self.msgs))).encode()]
    def fetch(self, mid, what): return "OK", [(b"x", self.msgs[int(mid) - 1])]
    def store(self, mid, op, flag): self.seen.add(int(mid))
    def logout(self): pass


def test_mailin_accepts_old_weekly_subject(tmp_path, monkeypatch):
    from panel_radar import mailin

    monkeypatch.setenv("SMTP_USER", "bot@example.com")
    monkeypatch.setenv("SMTP_PASSWORD", "x")
    monkeypatch.setenv("REPORT_RECIPIENTS", "me@example.com")
    csv_ok = "品牌,機型,刷新率（Hz）,來源說明\nASUS,Zenbook 14,120,官網\n".encode("utf-8-sig")
    fake = _FakeIMAP([
        _mail("Me <me@example.com>", "Re: [顯示器情報週報] 2026-11-23", "舊主旨.csv", csv_ok),
    ])
    sent = []
    st = mailin.fetch_corrections({"corrections_dir": str(tmp_path)}, imap_factory=fake, send=lambda *a: sent.append(a))
    assert st["messages"] == 1 and st["rows"] == 1
    assert sent and "面板雷達" in sent[0][0]


def test_entry_falls_back_to_display_intel_when_panel_radar_missing(tmp_path):
    repo, state, bindir = tmp_path / "repo", tmp_path / "state", tmp_path / "bin"
    (repo / "src" / "display_intel").mkdir(parents=True)
    (repo / "src" / "display_intel" / "__main__.py").write_text("# old\n", encoding="utf-8")
    (repo / "requirements.txt").write_text("", encoding="utf-8")
    state.mkdir()
    (state / "pydeps").mkdir()
    import hashlib
    (state / "pydeps" / ".hash").write_text(hashlib.sha256(b"").hexdigest() + "\n", encoding="utf-8")
    bindir.mkdir()
    log = tmp_path / "python.log"
    (bindir / "python").write_text(f'#!/bin/sh\necho "$@" >> "{log}"\nexit 0\n', encoding="utf-8")
    (bindir / "pip").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    for f in ("python", "pip"):
        (bindir / f).chmod(0o755)
    env = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}", DI_REPO_DIR=str(repo), DI_STATE_DIR=str(state),
               HOME=str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    r = subprocess.run(["sh", str(ROOT / "nas" / "web" / "entry.sh")], env=env, capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "-m display_intel web" in log.read_text(encoding="utf-8")
    (repo / "src" / "panel_radar").mkdir()
    (repo / "src" / "panel_radar" / "__main__.py").write_text("# new\n", encoding="utf-8")
    log.write_text("", encoding="utf-8")
    r = subprocess.run(["sh", str(ROOT / "nas" / "web" / "entry.sh")], env=env, capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "-m panel_radar web" in log.read_text(encoding="utf-8")


def test_nas_paths_and_container_stay_for_now():
    compose = (ROOT / "nas" / "web" / "docker-compose.yml").read_text(encoding="utf-8")
    setup = (ROOT / "nas" / "web" / "setup.sh").read_text(encoding="utf-8")
    entry = (ROOT / "nas" / "web" / "entry.sh").read_text(encoding="utf-8")
    root_compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert "container_name: display-intel-web" in compose
    assert "env_file: ../../../web-secrets/.env" in compose
    assert "/volume1/homes/display-intel" in setup
    assert "/volume1/homes/panel-radar" in setup
    assert "src/panel_radar/__main__.py" in entry
    assert "python -m panel_radar web" in entry and "python -m display_intel web" in entry
    assert "/volume1/homes/display-intel/repo" in root_compose
    assert "/volume1/homes/panel-radar/repo" in root_compose
    assert "/volume1/docker/panel-radar" not in root_compose
    docs = (ROOT / "docs" / "NAS網頁版安裝.md").read_text(encoding="utf-8")
    assert "一次搬家" in docs
    assert "8447" in docs
    step8 = docs.split("### 搬家 8.", 1)[1].split("### 搬家 9.", 1)[0]
    assert "/volume1/homes/nas-ops/config.json" in step8
    assert "services.display-intel-web.folder" in step8
    assert "remove-service" not in step8 or "不要用" in step8
