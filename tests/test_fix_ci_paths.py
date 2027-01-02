"""DI-086（12-29 交互攻擊、裁判確認）：測試 workflow 要涵蓋會上 NAS 的檔案（nas/、.github/、config/），PR 也要跑。"""
from fnmatch import fnmatch
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]


def _on():
    wf = yaml.safe_load((ROOT / ".github" / "workflows" / "tests.yml").read_text(encoding="utf-8"))
    return wf.get("on") or wf.get(True)  # PyYAML 會把 on 讀成 True


def _triggers(ev: dict, path: str) -> bool:
    if "paths" in ev:
        return any(fnmatch(path, p) for p in ev["paths"])
    return not any(fnmatch(path, p) for p in ev.get("paths-ignore") or [])


@pytest.mark.parametrize("path", ["nas/web/entry.sh", "nas/web/Dockerfile", "nas/web/setup.sh", ".github/workflows/report.yml",
                                  ".github/scripts/save-db.sh", "config/submission_schema.json", "src/panel_radar/web.py",
                                  "tests/test_web.py", "requirements.txt", "config.yaml"])
def test_code_changes_run_tests(path):
    on = _on()
    assert _triggers(on["push"], path) and _triggers(on["pull_request"], path)


@pytest.mark.parametrize("path", ["data/panel-radar.sqlite", "corrections/x.csv"])
def test_daily_data_commits_do_not_run_tests(path):
    assert not _triggers(_on()["push"], path)
