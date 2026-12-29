"""面板填報（submission.py＋網頁 /submit）測試：不需網路；資料全部是範例假資料。"""

import json
from datetime import date
from pathlib import Path

from display_intel import submission as S
from test_web import api, login, req, site  # noqa: F401（site 是 fixture）

EX_A = {"_example_note": "範例假資料", "core": {"panel_maker": "AUO", "case_alias": "EXAMPLE-A", "size_inch": 14,
                                              "resolution": "1920x1200", "source_ref": {"source_type": "manual", "source_date": "2026-12-27"}},
        "modules": {"r_corner": {"r_corner_design": "BM"},
                    "ground_truth_eval": {"predicted_mp_quarter": "2027Q3", "prediction_confidence": "low"}},
        "extra_attributes": {"example_custom_key": "範例值", "example_unknown_key": None}}
EX_B = {"core": {"panel_maker": "Other", "panel_maker_other": "範例面板廠", "case_alias": "EXAMPLE-B"}}


def schema_off(tmp: Path, *paths) -> Path:
    sch = S.load_schema()
    for p in paths:
        if p.startswith("modules."):
            sch["modules"][p.split(".")[1]]["enabled"] = False
        elif p == "extra":
            sch["extra_attributes"]["enabled"] = False
        else:
            next(f for f in sch["core"]["fields"] if f["key"] == p)["enabled"] = False
    out = tmp / "schema.json"
    out.write_text(json.dumps(sch, ensure_ascii=False), encoding="utf-8")
    return out


def test_schema_file_matches_spec_and_has_no_records():
    sch = S.load_schema()
    assert set(sch["modules"]) == {"r_corner", "ihv_features", "tcon_features", "optical_mech", "ground_truth_eval"}
    assert "records" not in sch and sch["duplicate_key"] == ["panel_maker", "case_alias"]
    assert sch["modules"]["ground_truth_eval"]["visibility"] == "reviewer_only"


def test_missing_fields_stay_null_no_guessing(tmp_path):
    st = S.Store(tmp_path)
    rec, err = st.save(EX_B)
    assert not err
    c, m = rec["core"], rec["modules"]
    assert c["size_inch"] is None and c["resolution"] == "" and c["panel_tech"] is None and c["refresh_rate_hz"] is None
    assert c["source_ref"] == {"source_type": None, "title": "", "sender_or_publisher": "", "source_date": None, "url": ""}
    assert m["r_corner"] == {"r_corner_design": None, "r_value_mm": None, "corner_compensation_note": ""}
    assert m["ihv_features"]["hdr_certification"] is None and m["ihv_features"]["gsync"] is None
    assert rec["extra_attributes"] == {} and c["status"] == "pending"
    rec, err = st.save(EX_A)
    assert not err and rec["modules"]["r_corner"]["r_value_mm"] is None  # 有設計方式、沒有 R 值 → 不推測
    assert rec["extra_attributes"] == {"example_custom_key": "範例值", "example_unknown_key": None}


def test_status_always_pending_and_type_checks(tmp_path):
    st = S.Store(tmp_path)
    rec, _ = st.save(dict(EX_A, status="approved", core=dict(EX_A["core"], status="approved", reviewed_by="me")))
    assert rec["core"]["status"] == "pending" and rec["core"]["reviewed_by"] == ""
    st.review(rec["record_id"], "approved", "審核者")
    again, _ = st.save(dict(EX_A, record_id=rec["record_id"], core=dict(EX_A["core"], size_inch=15.6)))
    assert again["core"]["status"] == "pending" and "重新審核" in again["core"]["review_note"]  # 改過內容退回待審核
    _, err = st.save({"core": {"panel_maker": "Nope", "case_alias": "", "size_inch": "14", "source_ref": {"url": "javascript:x"}}})
    assert any("不是選項" in e for e in err) and any("必填" in e for e in err) and any("數字" in e for e in err) and any("http" in e for e in err)
    _, err = st.save({"core": {"panel_maker": "Other", "case_alias": "Z"}})
    assert any("Other" in e for e in err)
    _, err = st.save(dict(EX_A))
    assert any("同面板廠" in e for e in err)


def test_extra_attribute_rules(tmp_path):
    st = S.Store(tmp_path)
    _, err = st.save({"core": {"panel_maker": "BOE", "case_alias": "E1"}, "extra_attributes": {"bad key!": 1, "size_inch": 2, "ok": [1]}})
    assert len(err) == 3
    _, err = st.save({"core": {"panel_maker": "BOE", "case_alias": "E2"}, "extra_attributes": {f"k{i}": i for i in range(31)}})
    assert any("最多 30" in e for e in err)  # 超過不截斷，整筆報錯


def test_import_dry_run_duplicates_and_unknown_fields(tmp_path):
    st = S.Store(tmp_path)
    st.save(EX_A)
    batch = [dict(EX_A), {"core": {"panel_maker": "BOE", "case_alias": "N1"}, "mystery": "x", "status": "approved"},
             {"panel_maker": "BOE", "case_alias": "n1 "}, {"core": {"panel_maker": "Nope", "case_alias": "N2"}}]
    r = st.import_records({"records": batch})
    assert r["dry_run"] and not r["written"] and r["added"] == 1 and len(r["skipped"]) == 2 and len(r["errors"]) == 1
    assert r["moved_to_extra"] == ["mystery"] and len(st.records()) == 1  # dry-run 不寫入
    r = st.import_records(batch, dry_run=False)
    recs = st.records()
    assert r["written"] and len(recs) == 2
    new = next(x for x in recs if x["core"]["case_alias"] == "N1")
    assert new["core"]["status"] == "pending" and new["extra_attributes"] == {"mystery": "x"}


def test_disabled_module_kept_but_hidden(tmp_path):
    st = S.Store(tmp_path)
    rec, _ = st.save(EX_A)
    st.schema_path = schema_off(tmp_path, "modules.r_corner", "resolution")
    sch = st.schema
    assert all("r_corner" not in p and "resolution" not in p for p, _, _ in S.columns(sch, reviewer=True))
    assert all("r_corner" not in p for p, _, _ in S.filters(sch))
    assert "R 角" not in S.to_csv(st.records(), sch) and "r_corner" not in S.to_json(st.records(), sch)
    again, err = st.save(dict(EX_B))
    assert not err and "r_corner" not in again["modules"]
    assert st.get(rec["record_id"])["modules"]["r_corner"]["r_corner_design"] == "BM"  # 既有資料保留不刪
    r = st.import_records([{"core": {"panel_maker": "LGD", "case_alias": "D1"}, "modules": {"r_corner": {"r_corner_design": "???"}}}])
    assert r["added"] == 1 and not r["errors"]  # 關閉的模組不報錯


def test_csv_formula_guard_and_eval(tmp_path):
    st = S.Store(tmp_path)
    rec, _ = st.save({"core": {"panel_maker": "SDC", "case_alias": "=cmd|' /C calc'!A0", "submitted_by": "@x"},
                      "extra_attributes": {"note": "+1"}})
    csv = S.to_csv(st.records(), st.schema)
    assert "'=cmd" in csv and "'@x" in csv and "'+1" in csv and "extra.note" in csv
    a, _ = st.save(EX_A)
    ev = a["modules"]["ground_truth_eval"]
    assert ev["prediction_snapshot_at"] and ev["predicted_mp_quarter"] == "2027Q3" and ev["actual_outcome"] is None
    _, err = st.update_eval(a["record_id"], {"predicted_mp_quarter": "2028Q1"})
    assert err and "快照" in err[0]  # 快照不可覆寫
    r, err = st.update_eval(a["record_id"], {"actual_mp_quarter": "2027Q4", "actual_outcome": "delayed",
                                             "error_category": "timing_error", "verified_at": "2028-01-10"})
    assert not err and r["modules"]["ground_truth_eval"]["predicted_mp_quarter"] == "2027Q3"
    r, err = st.update_eval(a["record_id"], {"predicted_mp_quarter": "2028Q2"}, new_snapshot=True)
    assert not err and r["eval_history"][0]["actual_outcome"] == "delayed" and r["modules"]["ground_truth_eval"]["actual_outcome"] is None
    st.update_eval(rec["record_id"], {"predicted_mp_quarter": "2026Q1"})
    m = S.eval_metrics(st.records(), today=date(2026, 12, 28))
    assert m["pending_verification"] == 1 and m["predicted"] == 2
    recs = st.records()
    # 快照要早於驗證日期才算（DI-062）；這筆模擬「2025-12 寫下、2026-04 驗證」
    recs[0]["modules"]["ground_truth_eval"].update(actual_outcome="as_predicted", verified_at="2026-04-01", actual_mp_quarter="2026Q1",
                                                   prediction_snapshot_at="2025-12-01T00:00:00+00:00")
    recs[1]["modules"]["ground_truth_eval"].update(actual_outcome="delayed", verified_at="2028-01-01", actual_mp_quarter="2028Q4",
                                                   error_category="timing_error")
    m = S.eval_metrics(recs, today=date(2026, 12, 28))
    # DI-093（12-29）：第二筆改過預測，照第一次寫下的 2027Q3 算（實際 2028Q4，差 5 季）→ 平均 (0 + 5) / 2
    assert m["hit_rate"] == 0.5 and m["quarter_error"] == 2.5 and m["error_breakdown"] == {"timing_error": 1, "（沒填）": 1}


def test_storage_only_in_state_with_backups(tmp_path):
    st = S.Store(tmp_path)
    for i in range(25):
        st.save({"core": {"panel_maker": "JDI", "case_alias": f"B{i}"}})
    assert oct((tmp_path / "submissions.json").stat().st_mode)[-3:] == "600"
    assert len(list((tmp_path / "submissions-backup").glob("*.json"))) == S.KEEP_BACKUPS


def test_web_pages_auth_review_and_layouts(site):  # noqa: F811
    app, base, tmp = site
    code, j = api(base, "/api/submit/save", "", {"core": {"panel_maker": "AUO", "case_alias": "X"}, "status": "approved"})
    assert code == 401 and not app.sub.records()  # 沒登入：不能寫，更不能寫 approved
    c = login(base, "correct%20horse")
    assert api(base, "/api/submit/save", c, EX_A, x=False)[0] == 403  # 沒有 X-DI 標頭
    code, j = api(base, "/api/submit/save", c, dict(EX_A, status="approved"))
    assert code == 200 and j["status"] == "pending"
    rid = j["id"]
    assert (tmp / "state" / "submissions.json").exists() and not (tmp / "submissions.json").exists()
    _, _, page = req(base + "/submit", headers={"Cookie": c})
    assert "EXAMPLE-A" not in page.split("審核佇列")[0] and "審核佇列（1）" in page  # 預設只列已核准
    assert 'class="drawer"' in page and "deskonly" in page and "mobonly" in page and "style=" not in page.split("<main")[-1]
    code, j = api(base, "/api/submit/review", c, {"id": rid, "status": "approved"})
    assert code == 200 and app.sub.get(rid)["core"]["reviewed_by"] and app.sub.get(rid)["core"]["reviewed_at"]
    _, _, page = req(base + "/submit", headers={"Cookie": c})
    assert "EXAMPLE-A" in page.split("審核佇列")[0]
    _, _, form = req(base + "/submit/new", headers={"Cookie": c})
    assert 'class="stepper"' in form and 'data-step="4"' in form and 'data-f="modules.r_corner.r_value_mm"' in form
    assert "ground_truth_eval" not in form  # 新增表單不放審核者專用模組
    _, _, ed = req(base + f"/submit/edit?id={rid}", headers={"Cookie": c})
    assert 'id="evbox"' in ed and "2027Q3" in ed
    code, h, body = req(base + "/submit/export.csv?core.panel_maker=AUO", headers={"Cookie": c})
    assert code == 200 and "attachment" in h["Content-Disposition"] and "EXAMPLE-A" in body
    assert "EXAMPLE-A" not in req(base + "/submit/export.csv?core.panel_maker=BOE", headers={"Cookie": c})[2]
    code, j = api(base, "/api/submit/import", c, {"records": [EX_B]})
    assert code == 200 and j["dry_run"] and j["added"] == 1 and len(app.sub.records()) == 1
    code, j = api(base, "/api/submit/import", c, {"records": [EX_B], "dry_run": False})
    assert j["written"] and len(app.sub.records()) == 2
    code, j = api(base, "/api/submit/eval", c, {"id": rid, "data": {"predicted_mp_quarter": "2029Q1"}})
    assert code == 400  # 快照不可覆寫
    app.sub.schema_path = schema_off(tmp, "modules.ihv_features", "panel_tech")
    _, _, page = req(base + "/submit?view=all", headers={"Cookie": c})
    _, _, form = req(base + "/submit/new", headers={"Cookie": c})
    body = req(base + "/submit/export.csv?view=all", headers={"Cookie": c})[2]
    for txt in (page, form, body):
        assert "G-Sync" not in txt and "面板技術" not in txt  # enabled=false：表單、列表、篩選、匯出一起隱藏


def test_js_block_builds_nested_payload(site):  # noqa: F811
    """用假的 DOM 不實際跑瀏覽器；只確認面板填報區塊存在、會送 X-DI、空值規則寫在程式裡。"""
    _, base, _ = site
    _, _, js = req(base + "/static/app.js")
    block = js.split("// 面板填報：")[1]
    # 12-29 瘦身：post 改用檔案開頭共用的 DI.post（帶 X-DI 標頭），不再每個區塊各複製一份
    shared = js.split("var DI=(function(){")[1].split("})();")[0]
    assert "function post(" in shared and "'X-DI':'1'" in shared
    assert "var post=DI.post" in block and "/api/submit/save" in block and "dry_run:true" in block
    assert "return v||null" in block  # 沒填的下拉、日期送 null
