"""步驟 4 行為修正（12-29 UX 攻擊 display-intel-0087、裁定 judge-0006）：DI-107、DI-091 補修、DI-108、DI-115、DI-113。
全部用虛構資料，不需網路與金鑰。"""
from datetime import datetime, timedelta, timezone

from display_intel import analytics, report, verify
from display_intel.db import DB, utcnow
from display_intel.schema import Confidence, Extraction, PanelSpec, RawArticle


def _art(i, tag="x"):
    return RawArticle(url=f"https://fake.example/{tag}/{i}", title=f"Fakebrand Model{tag}{i} laptop", source="S",
                      source_type="official", content=f"Fakebrand Model{tag}{i} has a 14-inch OLED panel.",
                      published=datetime.now(timezone.utc))


def _ingest(db, n, tag, tech="OLED"):
    items = []
    for i in range(n):
        ex = Extraction(relevant=True, panels=[PanelSpec(brand="Fakebrand", model=f"Model{tag}{i}", size_inch=14,
                                                         panel_tech=tech if i % 2 == 0 else "IPS LCD")])
        items.append((_art(i, tag), ex, []))
    verify.ingest(db, items)


def _send(db, cfg):
    """模擬一次真的寄出：標記已報告＋寫 runs 的 report 紀錄（有主旨）。"""
    ctx, _, _, ids = report.build_report(db, cfg)
    db.mark_reported(ids)
    db.log_run("report", utcnow(), {"events": len(ids), "subject": ctx["subject"]})
    db.conn.commit()
    return ctx


def _cfg(tmp_path):
    return {"schedule": {"timezone": "Asia/Taipei", "cadence": "weekly"},
            "report": {"output_dir": str(tmp_path), "subject_prefix": "[T]"}}


# ---------- DI-107：同一封信裡「本週新機」只有一個數字 ----------

def test_di107_wow_uses_same_new_models_as_header(tmp_path):
    db = DB(tmp_path / "x.sqlite")
    cfg = _cfg(tmp_path)
    _ingest(db, 3, "a")
    _send(db, cfg)
    _ingest(db, 25, "b")
    ctx, html, _, _ = report.build_report(db, cfg)
    wow = {w["metric"]: w for w in ctx["wow"]}
    assert ctx["kpis"][0]["value"] == wow["新機型數"]["now"] == "25"
    assert wow["新機型數"]["prev"] == "3"  # 上一期＝上次寄出的那批，不是 first_seen 滾動
    assert wow["新機型數"]["arrow"] == "" and "樣本太少" in wow["新機型數"]["delta"]  # 上期只有 3 款不畫箭頭
    # OLED 占比和信頭卡片同一批
    head = {k["label"]: k["value"] for k in ctx["kpis"]}
    assert head["OLED 占比"] == wow["OLED 占比"]["now"]
    # 期間文字寫真正的起點（上次寄出之後），不是固定往前 7 天
    assert "上次寄出" in ctx["period"] and "過去 7 天" not in ctx["period"]
    assert "▲ +22" not in html
    db.close()


def test_di107_arrow_only_with_enough_models(tmp_path):
    db = DB(tmp_path / "x.sqlite")
    cfg = _cfg(tmp_path)
    _ingest(db, 22, "a")
    _send(db, cfg)
    _ingest(db, 30, "b")
    ctx, _, _, _ = report.build_report(db, cfg)
    wow = {w["metric"]: w for w in ctx["wow"]}
    assert wow["新機型數"]["now"] == "30" and wow["新機型數"]["prev"] == "22"
    assert wow["新機型數"]["arrow"] == "▲" and wow["新機型數"]["delta"] == "+8"
    # 技術提及率的本期也是同一批
    oled = next(m for m in ctx["mentions"] if m["feature"] == "OLED")
    assert oled["count"] == 15 and oled["share"] == "50%"
    db.close()


def test_di107_counts_models_not_screen_options():
    now = utcnow()
    from display_intel.schema import PanelRecord

    def rec(key, model, res_w, seen):
        return PanelRecord(key=key, spec=PanelSpec(brand="Fakebrand", model=model, size_inch=16, res_w=res_w, res_h=1200),
                           confidence=Confidence.B, source_url="https://fake.example/" + key, source_name="虛構",
                           first_seen=seen, last_updated=seen)
    cur = [rec("a1", "Omen 16", 1920, now), rec("a2", "Omen 16", 2560, now), rec("b", "Envy 16", 1920, now)]
    prev = [rec("c", "Spectre 16", 1920, now - timedelta(days=8))]
    w = {x["metric"]: x for x in analytics.week_over_week([], now - timedelta(days=7), cur=cur, prev=prev)}
    assert w["新機型數"]["now"] == "2"  # 同一款兩種螢幕算一款，和信頭卡片一致


def test_di107_web_labels_are_rolling_7_days():
    from pathlib import Path
    import display_intel
    t = (Path(display_intel.__file__).parent / "templates/web/analysis.html").read_text()
    sec = t.split('id="wow"')[1].split("</details>")[0]
    assert "<th>最近 7 天</th><th>前 7 天</th>" in sec and "<th>本週</th>" not in sec


# ---------- DI-091 補修：品牌欄寫系列名或公司名的舊更正，拆分後仍對得到 ----------

class _R:
    def __init__(self, spec):
        self.spec, self.field_sources = spec, {}


def test_di091_lg_philips_not_split_and_old_correction_matches():
    from display_intel import corrections, extract
    assert extract._split_brand_field("LG PHILIPS", "Lp154wp1") == ("LG PHILIPS", "Lp154wp1")
    s = extract.normalize_identity(PanelSpec(brand="LG PHILIPS", model="Lp154wp1"))
    c = {"brand": "LG PHILIPS", "model": "Lp154wp1", "set": {}, "match": {}}
    assert corrections.matches(c, _R(s))


def test_di091_value_correction_still_matches_after_split():
    from display_intel import corrections, extract
    s = extract.normalize_identity(PanelSpec(brand="Lenovo ThinkPad", model="X1 Carbon"))
    assert (s.brand, s.model) == ("Lenovo", "ThinkPad X1 Carbon")
    for brand, model in [("Lenovo ThinkPad", "X1 Carbon"), ("Lenovo", "ThinkPad X1 Carbon")]:  # 拆分前、後的寫法都要對到
        c = {"brand": brand, "model": model, "set": {"refresh_hz": 120}, "match": {}}
        assert corrections.matches(c, _R(s)), (brand, model)
    other = {"brand": "Lenovo", "model": "ThinkPad X1 Yoga", "set": {"refresh_hz": 120}, "match": {}}
    assert not corrections.matches(other, _R(s))  # 別款不會被誤對
