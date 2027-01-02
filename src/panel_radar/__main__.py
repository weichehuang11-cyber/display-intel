"""總控（Orchestrator）：命令列入口。

用法：
  python -m panel_radar collect          # 蒐集 → 萃取 → 查核 → 寫入資料庫
  python -m panel_radar backfill-titles  # 替舊的非中文產業標題補台灣繁中（可重跑）
  python -m panel_radar report           # 產生報告，等到 09:30 寄出
  python -m panel_radar run              # collect + report（NAS 或本機一次跑完）
  python -m panel_radar check-sources    # 測試每個來源能否連線
  python -m panel_radar test-email       # 寄一封測試信
  python -m panel_radar demo             # 用範例資料產生報告（不需任何金鑰）

共用選項：--dry-run 不寄信、只產生檔案；--no-wait 不等到 09:30，立刻寄出
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from .config import load_config, slot_date

log = logging.getLogger("panel_radar")


def _at_today(cfg: dict, hhmm: str) -> datetime:
    tz = ZoneInfo(cfg["schedule"].get("timezone", "Asia/Taipei"))
    h, m = map(int, hhmm.split(":"))
    return datetime.now(tz).replace(hour=h, minute=m, second=0, microsecond=0)


def _already_collected(db, cfg: dict, profile: str) -> bool:
    """同一個蒐集日是否已經有同模式、成功完成的蒐集（備援排程用來避免重複執行）。"""
    import json
    from .config import slot_date
    today = slot_date(cfg)
    for started, finished, stats in db.conn.execute("SELECT started, finished, stats FROM runs WHERE stage = 'collect'"):
        s = json.loads(stats or "{}")
        if not finished or s.get("skipped") or not str(s.get("profile", "")).startswith(profile):
            continue
        try:
            t = datetime.fromisoformat(started)
        except (TypeError, ValueError):
            continue
        if slot_date(cfg, t if t.tzinfo else t.replace(tzinfo=ZoneInfo("UTC"))) == today:
            return True
    return False


def _send_at_for_slot(cfg: dict) -> datetime:
    """這個蒐集日的寄送時間（延遲到隔天凌晨的執行，寄送時間仍是前一天 22:00 → 已過就立刻寄）。"""
    tz = ZoneInfo(cfg["schedule"].get("timezone", "Asia/Taipei"))
    d = slot_date(cfg, datetime.now(tz))
    hh, mm = map(int, str(cfg["schedule"].get("send_at", "22:00")).split(":"))
    return datetime(d.year, d.month, d.day, hh, mm, tzinfo=tz)


def _already_reported(db, cfg: dict, now: datetime | None = None) -> bool:
    """是否已經寄出過週報。

    daily：同一個蒐集日寄過就算。
    weekly：本週（以 slot 的週日為起點）寄過就算。GitHub 排程若延遲超過 12 小時，
    拖到週一中午以後才跑，slot_date 會變成週一，只比對同一天會看不到週日的寄出紀錄，
    可能在週一 20:00 之後重複寄出。
    """
    weekly = (cfg.get("schedule") or {}).get("cadence") == "weekly"
    today = slot_date(cfg, now)
    week_start = today - timedelta(days=(today.weekday() + 1) % 7) if weekly else today
    for (started,) in db.conn.execute("SELECT started FROM runs WHERE stage = 'report'"):
        try:
            t = datetime.fromisoformat(started)
        except (TypeError, ValueError):
            continue
        d = slot_date(cfg, t if t.tzinfo else t.replace(tzinfo=ZoneInfo("UTC")))
        if week_start <= d <= today:
            return True
    return False


def _ensure_full_collect(cfg: dict) -> None:
    """週報寄出前檢查：本週的週日完整蒐集如果沒跑（GitHub 漏排程），當場補跑，跑到寄出前 6 分鐘為止。"""
    import copy
    from types import SimpleNamespace
    from .db import DB
    db = DB(cfg["report"]["database"])
    try:
        done = _already_collected(db, cfg, "full")
    finally:
        db.close()
    if done:
        return
    send_at = _at_today(cfg, cfg["schedule"].get("send_at", "22:00"))
    deadline = (send_at - timedelta(minutes=6)).strftime("%H:%M")
    log.warning("本週的週日完整蒐集沒有執行（GitHub 排程漏掉），寄出前先補跑，%s 收工", deadline)
    try:
        cmd_collect(copy.deepcopy(cfg), SimpleNamespace(profile="full", skip_if_done=False, deadline=deadline))
    except Exception:
        log.exception("補跑完整蒐集失敗，仍用現有資料寄出週報")


def cmd_collect(cfg: dict, args) -> int:
    from . import verify
    from .collect import collect
    from .db import DB, utcnow
    from .extract import extract_all
    from .llm import LLM

    started = utcnow()
    db = DB(cfg["report"]["database"])
    stats: dict = {}
    try:
        from .config import apply_profile
        apply_profile(cfg, profile=getattr(args, "profile", None))
        run = cfg["run"]
        cfg["llm"]["max_calls_per_run"] = run["max_ai_calls"]
        if getattr(args, "skip_if_done", False) and _already_collected(db, cfg, run["profile"]):
            log.info("今天（%s）的%s蒐集已經完成，這次備援排程跳過", slot_date(cfg), run["profile"])
            stats["skipped"] = True
            return 0
        stats["profile"] = run["profile"] + ("（展會月加碼）" if run["event_month"] else "")
        stats["tavily_queries"] = len(run["tavily_queries"])
        log.info("本次蒐集：%s，回看 %s 小時，Tavily %d 次查詢，AI 上限 %d 次",
                 stats["profile"], run["lookback_hours"], len(run["tavily_queries"]), run["max_ai_calls"])
        deadline = _at_today(cfg, getattr(args, "deadline", None) or cfg["schedule"].get("collect_deadline", "08:35"))
        tz = deadline.tzinfo
        # 只有在「截止時間之前」啟動才套用截止時間（避免手動在深夜執行時一開始就停止）
        stop_active = datetime.now(tz) < deadline
        should_stop = lambda: stop_active and datetime.now(tz) >= deadline

        # 週日用較準確的模型；不能用時 _working_llm 會自動改回預設模型
        if run.get("extract_model"):
            base = cfg["llm"]["extract_model"]
            cfg["llm"]["fallback_models"] = [base] + [m for m in cfg["llm"].get("fallback_models", []) if m != base]
            cfg["llm"]["extract_model"] = run["extract_model"]
        stats["rederived"] = verify.rederive_all(db)  # 衍生規格規則更新時，舊資料也套用新規則
        llm = _working_llm(cfg, stats)
        if llm is None:
            log.error("AI 無法使用，今天跳過萃取。原因：%s", stats["llm_probe"])
            return 1

        if run["collect_news"]:
            # Tavily 月用量保護：快到免費上限時減少或停止新聞搜尋
            hard_cap = (cfg.get("collection") or {}).get("tavily_monthly_hard_cap", 950)
            remaining = max(0, hard_cap - db.usage("tavily"))
            if len(run["tavily_queries"]) > remaining:
                log.warning("Tavily 本月剩 %d 次，新聞搜尋從 %d 次減為 %d 次", remaining, len(run["tavily_queries"]), remaining)
                run["tavily_queries"] = run["tavily_queries"][:remaining]
            src_errors: dict = {}
            articles, src_stats = collect(cfg, errors=src_errors)
            stats["sources"] = src_stats
            stats["source_errors"] = src_errors
            stats["after_keyword_filter"] = len(articles)
            articles = verify.dedupe_articles(articles, db)
            stats["after_dedupe"] = len(articles)
            # 官方與評測優先送 AI，其次是有全文的文章
            rank = {"official": 0, "review": 1, "media": 2, "aggregator": 3, "social": 4}
            articles.sort(key=lambda a: (rank.get(a.source_type, 5), a.content_level != "full"))
            results, ex_stats = extract_all(articles, llm, cfg["llm"], should_stop)
            processed = ex_stats.pop("processed")
            stats["extract"] = ex_stats | {"llm_calls": llm.calls}
            stats["ingest"] = verify.ingest(db, results)
            missing_zh = (stats["ingest"] or {}).get("title_zh_missing") or 0
            if missing_zh:
                log.info("新的非中文標題有 %d 則模型沒給 title_zh", missing_zh)
            for a in processed:
                db.add_article(a.url, a.title, a.source)
            db.add_usage("tavily", run.get("tavily_used", 0))

        # 歷史回溯：11/1 起每次順便做一點；手動選 backfill 時立刻執行
        from . import backfill
        if run["profile"] == "backfill" or backfill.due(cfg):
            try:
                stats["backfill"] = backfill.run(db, cfg, llm, should_stop, force=run["profile"] == "backfill")
            except Exception as exc:
                log.exception("回溯失敗（不影響已完成的蒐集）")
                stats["backfill"] = {"error": f"{type(exc).__name__}：{exc}"}

        # 規格補完：用剩下的 AI 額度補查缺少規格的機型
        if run.get("enrich_models"):
            from .enrich import enrich
            try:
                stats["enrich"] = enrich(db, cfg, llm, run["enrich_models"], should_stop)
            except Exception as exc:
                log.exception("規格補完失敗（不影響已完成的蒐集）")
                stats["enrich"] = {"error": f"{type(exc).__name__}：{exc}"}
        # 舊的非中文產業標題：一般萃取與補完之後，額度還有才補譯
        from .zh import backfill_title_zh
        try:
            stats["title_zh_backfill"] = backfill_title_zh(db, llm, should_stop)
        except Exception as exc:
            log.exception("舊標題補譯失敗（不影響已完成的蒐集）")
            stats["title_zh_backfill"] = {"error": f"{type(exc).__name__}：{exc}"}
        # 人工更正最後套用，確保蓋過本次新抓到的資料；先收 email 寄來的更正（回覆週報附 Excel）
        from . import corrections, mailin
        stats["corrections_email"] = mailin.run(cfg)
        try:
            stats["corrections"] = corrections.apply(db, cfg)
        except Exception as exc:
            log.exception("人工更正套用失敗（不影響已完成的蒐集）")
            stats["corrections"] = {"error": f"{type(exc).__name__}：{exc}"}
        stats["llm_calls_total"] = llm.calls
        if llm.switched:
            stats["llm_switched"] = llm.switched
        stats["tavily_month_total"] = db.usage("tavily")
        log.info("完成：%s", stats.get("ingest", {}))
        return 0
    finally:
        # 備援排程跳過時不寫紀錄：資料庫沒變，workflow 就不會多一個雜訊 commit
        if not stats.get("skipped"):
            db.log_run("collect", started, stats)
        db.close()
        _print_stats(stats)


def _working_llm(cfg: dict, stats: dict):
    """先用極短請求測試 AI；設定的模型不能用時，依序試 fallback_models。"""
    from .llm import LLM
    llm_cfg = dict(cfg["llm"])
    candidates = [llm_cfg["extract_model"]] + [m for m in llm_cfg.get("fallback_models", []) if m != llm_cfg["extract_model"]]
    probes = {}
    for model in candidates:
        llm_cfg["extract_model"] = model
        try:
            llm = LLM.from_config(llm_cfg)
        except Exception as exc:
            probes[model] = f"{type(exc).__name__}：{exc}"
            break  # 金鑰缺失之類的問題，換模型也沒用
        result = llm.probe()
        probes[model] = result
        log.info("AI 測試 %s：%s", model, result)
        if result == "ok":
            stats["llm_probe"] = probes
            stats["llm_model"] = model
            llm.fallbacks = [m for m in candidates[candidates.index(model) + 1:]]
            if model != cfg["llm"]["extract_model"]:
                log.warning("設定的模型 %s 無法使用，改用 %s。建議到 config.yaml 更新 extract_model", cfg["llm"]["extract_model"], model)
            return llm
    stats["llm_probe"] = probes
    return None


def _print_stats(stats: dict):
    src = stats.get("sources", {})
    if src:
        zero = [k for k, v in src.items() if v == 0]
        log.info("來源統計：共 %d 個，%d 個今天沒抓到文章%s", len(src), len(zero), f"（{', '.join(zero[:8])}）" if zero else "")
    for name, err in stats.get("source_errors", {}).items():
        log.info("來源失敗：%s → %s", name, err)
    for k in ("profile", "llm_probe", "after_keyword_filter", "after_dedupe", "extract", "ingest", "backfill", "enrich",
              "title_zh_backfill"):
        if k in stats:
            log.info("%s：%s", k, stats[k])


def cmd_report(cfg: dict, args) -> int:
    from .db import DB, utcnow
    from .llm import LLM
    from .mailer import send_report
    from .report import build_report

    send_at_slot = None
    if getattr(args, "skip_if_done", False) and not args.dry_run:
        db0 = DB(cfg["report"]["database"])
        try:
            if _already_reported(db0, cfg):
                log.info("今天（%s）的週報已經寄出，這次跳過，不會重複寄信", slot_date(cfg))
                return 0
        finally:
            db0.close()
        # 週日有好幾個週報排程（GitHub 常延遲數小時）：最早在寄送前 window 小時內開始的那一次負責寄出
        send_at_slot = _send_at_for_slot(cfg)
        window = float((cfg.get("schedule") or {}).get("report_window_hours", 2.0))
        early = (send_at_slot - datetime.now(send_at_slot.tzinfo)).total_seconds() / 3600
        if early > window:
            log.info("距離 %s 寄出還有 %.1f 小時，太早了，交給後面的排程", send_at_slot.strftime("%m/%d %H:%M"), early)
            return 0
    if getattr(args, "ensure_full", False) and (cfg.get("schedule") or {}).get("cadence") == "weekly":
        _ensure_full_collect(cfg)  # GitHub 漏掉週日完整蒐集時，寄出前先補跑
    started = utcnow()
    db = DB(cfg["report"]["database"])
    try:
        try:
            llm = LLM.from_config(cfg["llm"], role="summary")
        except Exception as exc:
            log.warning("AI 摘要不可用，改用規則摘要：%s", exc)
            llm = None
        from . import corrections, mailin
        mailin.run(cfg)  # 回覆週報寄來的更正，這次週報就生效
        try:
            corrections.apply(db, cfg)  # 改了 config.yaml 的人工更正，這次週報就生效
        except Exception:
            log.exception("人工更正套用失敗（仍繼續產生報告）")
        ctx, html, xlsx, ids = build_report(db, cfg, llm)
        log.info("報告已產生：%s", ctx["subject"])

        if args.dry_run:
            log.info("dry-run：不寄信。報告在 %s", Path(cfg["report"]["output_dir"]).resolve())
            return 0

        send_at = send_at_slot or _at_today(cfg, cfg["schedule"].get("send_at", "09:30"))
        wait = (send_at - datetime.now(send_at.tzinfo)).total_seconds()
        max_wait = float((cfg.get("schedule") or {}).get("report_window_hours", 2.0)) * 3600 if send_at_slot else 3 * 3600
        if not args.no_wait and 0 < wait <= max_wait:
            log.info("等待 %.0f 分鐘，%s 準時寄出", wait / 60, send_at.strftime("%H:%M"))
            time.sleep(wait)
        send_report(ctx["subject"], html, [xlsx])
        db.mark_reported(ids)
        db.log_run("report", started, {"events": len(ids), "subject": ctx["subject"]})
        return 0
    except Exception as exc:
        log.exception("報告失敗")
        _notify_failure(f"報告產生或寄送失敗：{exc}")
        return 1
    finally:
        db.close()


def _notify_failure(message: str):
    """失敗時寄一封簡短通知給寄件帳號本人。"""
    try:
        from .config import env
        from .mailer import send_report
        user = env("SMTP_USER")
        if user:
            send_report("[面板雷達] 執行失敗通知", f"<p>{message}</p><p>請到 GitHub 的 Actions 頁面查看詳細紀錄。</p>", [], [user])
    except Exception:
        log.exception("連失敗通知都寄不出去")


def cmd_run(cfg: dict, args) -> int:
    try:
        cmd_collect(cfg, args)
    except Exception:
        log.exception("蒐集階段失敗，仍繼續產生報告")
    return cmd_report(cfg, args)


def cmd_check_sources(cfg: dict, args) -> int:
    from .collect import check_sources
    results = check_sources(cfg)
    for name, status, note in results:
        print(f"{status:4}  {name}  {note}")
    bad = [r for r in results if r[1] != "OK"]
    print(f"\n共 {len(results)} 個來源，{len(results) - len(bad)} 個正常，{len(bad)} 個需要處理")
    return 0


def cmd_doctor(cfg: dict, args) -> int:
    """自我檢查：資料夾搬動、換主機（NAS）後跑一次，確認每個路徑與設定都正確。只顯示金鑰「有沒有設定」，不顯示內容。"""
    import os
    import sqlite3
    from .config import ROOT, env
    from . import corrections
    ok_all = True

    def line(ok: bool, what: str, detail: str = "", fix: str = ""):
        nonlocal ok_all
        ok_all &= ok
        print(f"{'✅' if ok else '❌'} {what}" + (f"：{detail}" if detail else ""))
        if not ok and fix:
            print(f"   → 修正方法：{fix}")

    print(f"執行位置：{'GitHub Actions' if os.environ.get('GITHUB_ACTIONS') else '本機／NAS'}；程式資料夾：{ROOT}\n")
    line((ROOT / "config.yaml").exists(), "設定檔", str(ROOT / "config.yaml"),
         "config.yaml 要放在程式資料夾裡（NAS：docker-compose.yml 同一層）")
    db_path = Path(cfg["report"]["database"])
    if db_path.exists():
        try:
            con = sqlite3.connect(str(db_path))
            n = con.execute("SELECT COUNT(*) FROM panels").fetchone()[0]
            last = con.execute("SELECT MAX(started) FROM runs").fetchone()[0] or "（沒有紀錄）"
            con.execute("BEGIN IMMEDIATE")
            con.rollback()
            con.close()
            line(True, "資料庫", f"{db_path}（{n} 筆面板紀錄，最近一次執行 {str(last)[:16]} UTC）")
        except Exception as exc:
            line(False, "資料庫", f"{db_path} 無法讀寫（{type(exc).__name__}）",
                 "檢查資料夾權限；NAS 上要讓 Docker 有這個資料夾的讀寫權限")
    else:
        line(False, "資料庫", f"找不到 {db_path}",
             "把舊的 data/intel.sqlite 或 data/panel-radar.sqlite 複製到這個位置；搬動資料夾後要一起搬 data 資料夾，否則會從零開始")
    for name, path in (("報告輸出資料夾", Path(cfg["report"]["output_dir"])), ("人工更正資料夾", corrections.corrections_dir(cfg))):
        try:
            path.mkdir(parents=True, exist_ok=True)
            probe = path / ".write-test"
            probe.write_text("ok")
            probe.unlink()
            extra = ""
            if name == "人工更正資料夾":
                files = [p.name for p in path.iterdir() if p.suffix.lower() in (".xlsx", ".csv") and not p.name.startswith("~$")]
                items, errs = corrections.load_files(cfg)
                extra = f"（{len(files)} 個檔案、{len(items)} 項更正" + (f"、{len(errs)} 個格式問題" if errs else "") + "）"
            line(True, name, f"{path}{extra}")
        except Exception as exc:
            line(False, name, f"{path} 無法寫入（{type(exc).__name__}）", "檢查資料夾是否存在、Docker 是否有讀寫權限")
    for key, need in (("GEMINI_API_KEY", True), ("SMTP_USER", True), ("SMTP_PASSWORD", True), ("REPORT_RECIPIENTS", True),
                      ("TAVILY_API_KEY", False)):
        has = bool(env(key))
        line(has or not need, f"金鑰 {key}", "已設定" if has else ("未設定" + ("" if need else "（選用）")),
             "NAS：寫在程式資料夾的 .env；GitHub：Settings → Secrets")
    now = datetime.now(ZoneInfo(cfg["schedule"].get("timezone", "Asia/Taipei")))
    line(True, "時間", f"{now:%Y-%m-%d %H:%M}（台灣時間）；TZ={os.environ.get('TZ', '未設定')}")
    print("\n" + ("全部正常。" if ok_all else "有項目需要修正，修好後再跑一次這個檢查。"))
    return 0 if ok_all else 1


def cmd_test_email(cfg: dict, args) -> int:
    from .mailer import send_report
    send_report("[面板雷達] 測試信", "<p>收到這封信，代表寄信設定成功。</p>", [])
    print("測試信已寄出，請檢查收件匣（也看看垃圾郵件）。")
    return 0


def cmd_demo(cfg: dict, args) -> int:
    from .demo import run_demo
    path = run_demo(cfg)
    print(f"範例報告已產生：{path}")
    return 0


def cmd_archive(cfg: dict, args) -> int:
    """週報網頁存檔：只寫到本機 output/archive（或 --out），不公開、不上傳、不寄信。"""
    from .archive import build_archive
    from .db import DB
    db = DB(cfg["report"]["database"])
    try:
        out = build_archive(db, cfg, args.out)
    finally:
        db.close()
    log.info("用瀏覽器打開 %s 就能看；這個資料夾不要放到公開的地方", (out / "index.html").resolve())
    return 0


def preview_merge(db_path, limit: int = 200) -> dict:
    """DI-088（12-29）：改資料規則的 PR 合併前先看「下一次蒐集會合併幾筆、哪幾筆」。
    在暫存複本上跑一次重算＋合併，原本的資料庫完全不動。"""
    import shutil
    import tempfile
    from .db import DB
    from . import verify
    src = Path(db_path)
    with tempfile.TemporaryDirectory(prefix="di-preview-") as td:
        tmp = Path(td) / "preview.sqlite"
        shutil.copyfile(src, tmp)
        db = DB(tmp)
        try:
            before = {r.key: r for r in db.all_panels()}
            db.conn.execute("DELETE FROM key_moves")
            rederived = verify.rederive_all(db)
            merged = verify.consolidate(db)
            moves = db.key_moves()
            after = db.conn.execute("SELECT count(*) FROM panels").fetchone()[0]
        finally:
            db.conn.close()
    rows = []
    for old, new in sorted(moves.items())[:limit]:
        r = before.get(old)
        rows.append({"old": old, "new": new, "name": f"{r.spec.brand} {r.spec.model}" if r else ""})
    return {"before": len(before), "after": after, "merged": merged, "rederived": rederived, "moves": rows}


def cmd_preview_merge(cfg: dict, args) -> int:
    res = preview_merge(args.db or cfg["report"]["database"])
    print(f"資料庫 {res['before']} 筆 → 下一次蒐集後 {res['after']} 筆：會合併 {res['merged']} 筆、重算 {res['rederived']} 筆（原檔沒動）")
    for m in res["moves"]:
        print(f"  {m['name']}：{m['old']} → {m['new']}")
    return 0


def cmd_backfill_titles(cfg: dict, args) -> int:
    """只補舊產業標題的 title_zh，不蒐集新聞、不寄信。"""
    from .db import DB, utcnow
    from .zh import backfill_title_zh

    started = utcnow()
    db = DB(cfg["report"]["database"])
    stats: dict = {}
    try:
        llm = _working_llm(cfg, stats)
        if llm is None:
            log.error("AI 無法使用，這次不補譯標題。原因：%s", stats.get("llm_probe"))
            return 1
        stats["title_zh_backfill"] = backfill_title_zh(db, llm)
        stats["llm_calls_total"] = llm.calls
        if llm.switched:
            stats["llm_switched"] = llm.switched
        log.info("舊標題補譯完成：%s", stats["title_zh_backfill"])
        return 0
    finally:
        db.log_run("backfill-titles", started, stats)
        db.close()
        _print_stats(stats)


def cmd_web(cfg: dict, args) -> int:
    """NAS 網頁版：只有你連得到（Tailscale），要密碼登入。蒐集和週報照舊在 GitHub Actions。"""
    from .web import serve
    return serve(cfg)


def cmd_web_update(cfg: dict, args) -> int:
    """給 NAS 維運頁或手動用：拉最新 main，網頁服務會重新讀資料或用新程式重開。"""
    from .web import update_cli
    res = update_cli(cfg)
    print(json.dumps(res, ensure_ascii=False))
    return 0 if res["ok"] else 1


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")
    p = argparse.ArgumentParser(prog="panel_radar", description="筆電面板雷達 agent")
    p.add_argument("command", choices=["collect", "report", "run", "check-sources", "test-email", "demo", "doctor", "archive", "web",
                                        "web-update", "preview-merge", "backfill-titles"])
    p.add_argument("--config", default=None)
    p.add_argument("--out", default=None, help="archive：網頁存檔要寫到哪個資料夾（預設 output/archive）")
    p.add_argument("--db", default=None, help="preview-merge：要預覽的資料庫（預設設定檔裡的那份；只讀，不會改）")
    p.add_argument("--dry-run", action="store_true", help="不寄信，只產生報告檔案")
    p.add_argument("--no-wait", action="store_true", help="不等到寄送時間，立刻寄出")
    p.add_argument("--skip-if-done", action="store_true", help="同一個蒐集日已完成同模式的蒐集就跳過（備援排程用）")
    p.add_argument("--ensure-full", action="store_true", help="週報寄出前，若本週週日完整蒐集沒跑就先補跑")
    p.add_argument("--profile", choices=["auto", "light", "full", "enrich", "backfill"], default="auto",
                   help="蒐集模式：auto 依星期自動；light 輕量；full 完整；enrich 只補查缺少的規格；backfill 只做歷史回溯")
    args = p.parse_args(argv)
    cfg = load_config(args.config)
    handler = {"collect": cmd_collect, "report": cmd_report, "run": cmd_run,
               "check-sources": cmd_check_sources, "test-email": cmd_test_email, "demo": cmd_demo,
               "doctor": cmd_doctor, "archive": cmd_archive,
               "web": cmd_web, "web-update": cmd_web_update, "preview-merge": cmd_preview_merge,
               "backfill-titles": cmd_backfill_titles}[args.command]
    return handler(cfg, args)


if __name__ == "__main__":
    sys.exit(main())
