"""DI-089、DI-094、DI-095（12-29 交互攻擊、裁判確認）：與上期比較的期間、台灣時間的日期與季別、網頁歷期留住寄出時的數字。
全部用虛構資料。"""
import json
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from display_intel import analytics, archive, report
from display_intel.db import DB
from display_intel.schema import Confidence, PanelRecord, PanelSpec

TW = ZoneInfo("Asia/Taipei")


def _rec(key, seen, announced=None):
    return PanelRecord(key=key, spec=PanelSpec(brand="Fakebrand", model=key, size_inch=14), confidence=Confidence.B,
                       source_url="https://example.com/" + key, source_name="虛構", first_seen=seen, last_updated=seen,
                       announced=announced)


def _sent(db, at, subj="[顯示器情報週報] 虛構｜新機 2・更新 1"):
    db.conn.execute("INSERT INTO runs (stage, started, finished, stats) VALUES (?,?,?,?)",
                    ("report", at.isoformat(), at.isoformat(), json.dumps({"events": 1, "subject": subj}, ensure_ascii=False)))


def test_di089_period_starts_at_last_send(tmp_path):
    db = DB(tmp_path / "x.sqlite")
    s1 = datetime(2026, 12, 13, 19, 52, tzinfo=timezone.utc)   # 12-14 03:52 台灣（延遲寄出）
    s2 = datetime(2026, 12, 20, 14, 0, tzinfo=timezone.utc)    # 12-20 22:00 台灣
    _sent(db, s1)
    _sent(db, s2)
    db.conn.execute("INSERT INTO runs (stage, started, finished, stats) VALUES ('collect', ?, ?, '{}')", (s2.isoformat(), s2.isoformat()))
    now = datetime(2026, 12, 27, 22, 0, tzinfo=TW)
    start, prev = report.report_periods(db, now, 7)
    assert start == s2 and prev == s1
    # 週日 20:00（上一期寄出前）蒐集到的那批算上一期，不再算進本期
    old = _rec("a", datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc))
    new = _rec("b", datetime(2026, 12, 22, 3, 0, tzinfo=timezone.utc))
    prev_only = _rec("c", datetime(2026, 12, 15, 3, 0, tzinfo=timezone.utc))
    w = analytics.week_over_week([old, new, prev_only], start, 7, prev_start=prev)
    got = {x["metric"]: (x["now"], x["prev"]) for x in w}
    assert got["新機型數"] == ("1", "2")
    db.close()


def test_di089_no_previous_send_keeps_old_rule(tmp_path):
    db = DB(tmp_path / "x.sqlite")
    now = datetime(2026, 12, 27, 22, 0, tzinfo=TW)
    start, prev = report.report_periods(db, now, 7)
    assert start == datetime(2026, 12, 20, 0, 0, tzinfo=TW) and prev == start - timedelta(days=7)
    db.close()


def test_di094_dates_and_quarters_in_taipei():
    late = datetime(2026, 3, 31, 17, 30, tzinfo=timezone.utc)  # 台灣 4/1 01:30
    r = _rec("q", late, announced=late)
    assert analytics.record_date(r).isoformat() == "2026-04-01"
    assert analytics.quarter_of(r) == "2026 Q2"
    naive = datetime(2026, 6, 30, 20, 0)  # 沒時區當 UTC → 台灣 7/1
    assert analytics.record_date(_rec("n", naive)).isoformat() == "2026-07-01"


def test_di095_issue_keeps_sent_numbers(tmp_path):
    db = DB(tmp_path / "x.sqlite")
    at = datetime(2026, 12, 20, 14, 0, tzinfo=timezone.utc)
    _sent(db, at + timedelta(seconds=3), "[顯示器情報週報] 2026-12-20｜新機 11・更新 40・平台 0・產線 0・傳聞 0")
    ev = [{"reported_at": at.isoformat(), "category": "industry", "payload": {}, "confidence": "B"}]
    assert archive.sent_summary(db, ev) == "新機 11・更新 40・平台 0・產線 0・傳聞 0"
    assert archive.sent_summary(db, [{"category": "industry"}]) == ""
    db.close()
