"""DI-078、DI-082（12-28 攻擊檢視、裁判確認）：資料庫推不上去要重試並紅燈、週報期別日期用排程那天。只用虛構時間。"""
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from display_intel import archive, report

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
    assert "for i in 1 2 3" in step and "git rebase --abort" in step and "::error::" in step and "exit 1" in step
