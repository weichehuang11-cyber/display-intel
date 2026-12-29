"""DI-062、DI-075（12-28 攻擊檢視、裁判確認）：預測快照時間只由伺服器寫、事後補登不算命中率、核准後改結果留紀錄、
去重比對做 NFKC。只用虛構填報資料，tmp_path 裡的 submissions.json。"""
from pathlib import Path

import pytest

from display_intel import submission as S

ROOT = Path(__file__).resolve().parents[1]
EV = "ground_truth_eval"


@pytest.fixture()
def st(tmp_path):
    return S.Store(tmp_path, ROOT / "config" / "submission_schema.json")


def _pm(st):
    f = [f for f in st.schema["core"]["fields"] if f["key"] == "panel_maker"][0]
    v = (f.get("options") or f.get("choices") or ["AUO"])[0]
    return v["value"] if isinstance(v, dict) else v


def test_backdated_snapshot_not_accepted_on_save(st):
    rec, err = st.save({"panel_maker": _pm(st), "case_alias": "虛構案甲",
                        "modules": {EV: {"prediction_snapshot_at": "2021-01-01T00:00:00+08:00", "predicted_tech_judgment": "虛構判斷"}}})
    assert not err
    ev = rec["modules"][EV]
    assert not ev["prediction_snapshot_at"].startswith("2021") and ev["claimed_snapshot_at"].startswith("2021")


def test_backdated_snapshot_not_accepted_on_import(st):
    r = st.import_records([{"panel_maker": _pm(st), "case_alias": "虛構案乙",
                            "modules": {EV: {"prediction_snapshot_at": "2022-03-15T09:00:00+08:00", "predicted_mp_quarter": "2025Q1",
                                             "actual_mp_quarter": "2025Q1", "actual_outcome": "as_predicted", "verified_at": "2024-10-01"}}}],
                          dry_run=False)
    assert r["added"] == 1
    rec = st.records()[0]
    ev = rec["modules"][EV]
    assert ev["claimed_snapshot_at"].startswith("2022") and not ev["prediction_snapshot_at"].startswith("2022")
    m = S.eval_metrics(st.records())
    assert m["late_entries"] == 1 and m["verified"] == 0 and m["hit_rate"] is None  # 事後補登不灌水


def test_update_eval_cannot_set_snapshot_time(st):
    rec, _ = st.save({"panel_maker": _pm(st), "case_alias": "虛構案丙"})
    r, err = st.update_eval(rec["record_id"], {"predicted_mp_quarter": "2027Q1", "prediction_snapshot_at": "2020-01-01T00:00:00+00:00"})
    assert not err and not r["modules"][EV]["prediction_snapshot_at"].startswith("2020")


def test_rejected_records_not_in_metrics(st):
    rec, _ = st.save({"panel_maker": _pm(st), "case_alias": "虛構案丁", "modules": {EV: {"predicted_mp_quarter": "2026Q1"}}})
    recs = st.records()
    recs[0]["modules"][EV].update(prediction_snapshot_at="2025-01-01T00:00:00+00:00", verified_at="2026-04-01",
                                  actual_outcome="as_predicted", actual_mp_quarter="2026Q1")
    assert S.eval_metrics(recs)["verified"] == 1
    recs[0]["core"]["status"] = "rejected"
    assert S.eval_metrics(recs)["verified"] == 0


def test_change_after_approval_is_logged(st):
    rec, _ = st.save({"panel_maker": _pm(st), "case_alias": "虛構案戊", "modules": {EV: {"predicted_tech_judgment": "虛構"}}})
    st.review(rec["record_id"], "approved", "網頁登入者")
    r, err = st.update_eval(rec["record_id"], {"actual_outcome_note": "改了結果"})
    assert not err and r["core"]["status"] == "approved"
    ch = st.get(rec["record_id"])["eval_changes"]
    assert ch[-1]["note"] == "核准後修改" and ch[-1]["changed"]["actual_outcome_note"][1] == "改了結果"


@pytest.mark.parametrize("a,b", [("虛構案Ａ", "虛構案A"), ("測試案１", "測試案1"), ("ＡＢＣ", "abc")])
def test_dup_key_nfkc(st, a, b):
    rec, err = st.save({"panel_maker": _pm(st), "case_alias": a})
    assert not err
    rec2, err2 = st.save({"panel_maker": _pm(st), "case_alias": b})
    assert rec2 is None and any("已經有" in e for e in err2)


# ---------------------------------------------------------------- 12-29 交互攻擊後補修（DI-093、DI-075 空白標點）
from datetime import date


def _rec(ev, hist=None, status="approved"):
    r = {"record_id": "x", "core": {"status": status}, "modules": {EV: ev}}
    if hist:
        r["eval_history"] = hist
    return r


def test_di093_resnapshot_before_result_does_not_raise_hit_rate():
    """先寫 2027Q1（錯），結果出來前新增快照改成 2027Q3：照第一次的預測算，不算命中、誤差 2 季。"""
    first = {"predicted_mp_quarter": "2027Q1", "prediction_snapshot_at": "2026-12-01T00:00:00+08:00"}
    now = {"predicted_mp_quarter": "2027Q3", "prediction_snapshot_at": "2027-05-01T00:00:00+08:00",
           "actual_mp_quarter": "2027Q3", "actual_outcome": "as_predicted", "verified_at": "2027-09-30"}
    m = S.eval_metrics([_rec(now, [first])], today=date(2027, 10, 1))
    assert m["verified"] == 1 and m["hit_rate"] == 0.0 and m["quarter_error"] == 2.0 and m["resnapshotted"] == 1


def test_di093_prediction_for_past_quarter_not_counted():
    """2026-12-29 才寫「2025Q2 量產」：寫下時那季已經過了，不算預測。"""
    ev = {"predicted_mp_quarter": "2025Q2", "prediction_snapshot_at": "2026-12-29T09:00:00+08:00",
          "actual_mp_quarter": "2025Q2", "actual_outcome": "as_predicted", "verified_at": "2026-12-30"}
    good = {"predicted_mp_quarter": "2027Q2", "prediction_snapshot_at": "2026-12-29T09:00:00+08:00",
            "actual_mp_quarter": "2027Q2", "actual_outcome": "as_predicted", "verified_at": "2027-06-30"}
    m = S.eval_metrics([_rec(ev), _rec(good)], today=date(2027, 7, 1))
    assert m["hindsight_entries"] == 1 and m["verified"] == 1 and m["hit_rate"] == 1.0


def test_di093_plain_record_unchanged():
    ev = {"predicted_mp_quarter": "2027Q2", "prediction_snapshot_at": "2026-12-29T09:00:00+08:00",
          "actual_mp_quarter": "2027Q3", "actual_outcome": "delayed", "verified_at": "2027-09-30"}
    m = S.eval_metrics([_rec(ev)], today=date(2027, 10, 1))
    assert m["verified"] == 1 and m["hit_rate"] == 0.0 and m["quarter_error"] == 1.0 and m["resnapshotted"] == 0


@pytest.mark.parametrize("a,b", [("Fake-Case A", "fake case a"), ("FakeCaseA", "Fake Case A"), ("假案（甲）", "假案 甲"),
                                 ("Fake_Case.A", "FAKE CASE A")])
def test_di075_whitespace_and_punctuation_same(st, a, b):
    pm = _pm(st)
    r1, e1 = st.save({"panel_maker": pm, "case_alias": a})
    assert not e1
    assert S.dup_key(r1, st.schema) == S.dup_key({"core": {**r1["core"], "case_alias": b}}, st.schema)
