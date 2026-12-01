"""用 email 送人工更正（11/30 使用者回饋：上傳到 GitHub 太麻煩）。

使用方式：回覆週報 email（主旨要以 Re:／回覆： 開頭，或含「更正」）給寄報告的 Gmail 帳號，附上改好的 Excel／CSV。
每次蒐集與產生週報前：
1. 用同一組 SMTP_USER／SMTP_PASSWORD（Gmail 應用程式密碼）以 IMAP 讀收件匣裡「未讀」的信
2. 只接受寄件人是 SMTP_USER 或 REPORT_RECIPIENTS、而且 Gmail 驗證通過（DKIM／SPF／DMARC pass）的信
3. 附件解析成更正列，重新寫成乾淨的 CSV 存到 corrections 資料夾（不存原始檔：Excel 內含作者名稱等資訊，repo 是公開的）
4. 把信標成已讀，回信告訴寄件人收到幾列、哪些列格式錯誤
任何一步失敗都只記 log，不影響蒐集與寄報告。
"""

from __future__ import annotations

import csv
import email
import imaplib
import logging
import re
import tempfile
from datetime import datetime, timedelta, timezone
from email.header import decode_header, make_header
from email.utils import parseaddr
from pathlib import Path

from .config import env

log = logging.getLogger(__name__)


def mask_email(addr: str) -> str:
    """遮罩 email 本機端名稱，只保留首字與網域，避免完整明文出現在 log。"""
    addr = (addr or "").strip()
    if "@" not in addr:
        return "***" if addr else "***"
    local, _, domain = addr.partition("@")
    if not local or not domain:
        return "***"
    return f"{local[0]}***@{domain}"


# 只收「回覆週報」（Re:／回覆：…顯示器情報…）或主旨含「更正」的信；系統自己寄出的週報（寄件帳號也收到副本時）不算
SUBJECT_RE = re.compile(r"^\s*((re|回覆|答覆|fw|fwd|轉寄)\s*[:：].*顯示器情報|.*更正)", re.I)
OWN_SUBJECT_RE = re.compile(r"^\s*\[顯示器情報\]\s*(已收到人工更正|執行失敗通知)")
ATTACH_EXT = (".xlsx", ".csv")
AUTH_PASS_RE = re.compile(r"\b(dkim|spf|dmarc)=pass\b", re.I)


def _decode(v) -> str:
    try:
        return str(make_header(decode_header(v or "")))
    except Exception:
        return str(v or "")


def allowed_senders() -> set[str]:
    out = {(env("SMTP_USER") or "").strip().lower()}
    out |= {x.strip().lower() for x in (env("REPORT_RECIPIENTS") or "").split(",") if x.strip()}
    return {x for x in out if x}


def authenticated(msg) -> bool:
    """Gmail 收信時會加 Authentication-Results；寄件網域驗證有過才收（防偽造寄件人）。
    自己寄給自己（同一個 Gmail 帳號）的信可能沒有這個標頭，但會有 Gmail 內部的 Received 紀錄，一併接受。"""
    results = " ".join(str(h) for h in (msg.get_all("Authentication-Results") or []) + (msg.get_all("ARC-Authentication-Results") or []))
    if AUTH_PASS_RE.search(results):
        return True
    sender = parseaddr(msg.get("From", ""))[1].lower()
    return bool(not results and sender == (env("SMTP_USER") or "").lower() and "gmail.com" in " ".join(msg.get_all("Received") or []))


def write_clean_csv(items_rows: list[list], dest: Path) -> int:
    """把解析過的表格（含表頭）重新寫成 CSV，只保留更正用的欄位。回傳資料列數。"""
    from .corrections import SHEET_COLUMNS, _HEAD_MAP, _head_key
    head_i = next((i for i, r in enumerate(items_rows[:20]) if {"品牌", "機型"} <= {_head_key(c) for c in r}), None)
    if head_i is None:
        return 0
    fields = [_HEAD_MAP.get(_head_key(c)) for c in items_rows[head_i]]
    out_rows = []
    for row in items_rows[head_i + 1:]:
        vals = {f: ("" if v is None else str(v).strip()) for f, v in zip(fields, row) if f}
        if vals.get("brand") and vals.get("model") and any(v for k, v in vals.items() if k not in ("brand", "model", "match_size", "match_res", "note")):
            out_rows.append([vals.get(f, "") for _, f in SHEET_COLUMNS])
    if not out_rows:
        return 0
    dest.parent.mkdir(parents=True, exist_ok=True)
    with open(dest, "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh)
        w.writerow([h for h, _ in SHEET_COLUMNS])
        w.writerows(out_rows)
    return len(out_rows)


def fetch_corrections(cfg: dict, imap_factory=None, now: datetime | None = None, send=None) -> dict:
    """讀收件匣的更正信。回傳 {"messages", "files", "rows", "errors", "skipped"}。"""
    from .corrections import _rows_from_file, corrections_dir, parse_rows
    user, pw = env("SMTP_USER"), (env("SMTP_PASSWORD") or "").replace(" ", "")
    if not user or not pw:
        return {"skipped": "未設定 SMTP_USER／SMTP_PASSWORD"}
    if (cfg.get("corrections_email") or {}).get("enabled") is False:
        return {"skipped": "config.yaml 關閉了 email 更正"}
    now = now or datetime.now(timezone.utc)
    stats = {"messages": 0, "files": [], "rows": 0, "errors": [], "ignored": 0}
    imap = (imap_factory or imaplib.IMAP4_SSL)(env("IMAP_HOST") or "imap.gmail.com")
    try:
        imap.login(user, pw)
        imap.select("INBOX")
        since = (now - timedelta(days=21)).strftime("%d-%b-%Y")
        typ, data = imap.search(None, "UNSEEN", "SINCE", since)
        ids = (data[0] or b"").split() if typ == "OK" else []
        ok_senders = allowed_senders()
        for mid in ids:
            typ, parts = imap.fetch(mid, "(BODY.PEEK[])")  # PEEK：不是更正信就維持未讀
            if typ != "OK" or not parts or not isinstance(parts[0], tuple):
                continue
            msg = email.message_from_bytes(parts[0][1])
            subject = _decode(msg.get("Subject"))
            sender = parseaddr(msg.get("From", ""))[1].lower()
            files = [p for p in msg.walk() if p.get_filename() and _decode(p.get_filename()).lower().endswith(ATTACH_EXT)]
            if not files or not SUBJECT_RE.search(subject) or OWN_SUBJECT_RE.search(subject):
                continue  # 不是更正信：不動它
            if sender not in ok_senders or not authenticated(msg):
                stats["ignored"] += 1
                log.warning("略過一封更正信：寄件人不在名單或驗證未通過（%s）", mask_email(sender))
                imap.store(mid, "+FLAGS", "\\Seen")
                continue
            stats["messages"] += 1
            got, errs = 0, []
            for part in files:
                name = _decode(part.get_filename())
                suffix = Path(name).suffix.lower()
                with tempfile.TemporaryDirectory() as td:
                    tmp = Path(td) / f"in{suffix}"
                    tmp.write_bytes(part.get_payload(decode=True) or b"")
                    try:
                        rows = _rows_from_file(tmp)
                    except Exception as exc:
                        errs.append(f"［{name}］無法讀取：{type(exc).__name__}")
                        continue
                items_, perrs = parse_rows(rows, name)
                errs += perrs
                if not items_:
                    if not perrs:
                        errs.append(f"［{name}］沒有找到要更正的列（品牌、機型以外的欄位都是空白）")
                    continue
                dest = corrections_dir(cfg) / f"email-{now:%Y%m%d-%H%M}-{len(stats['files']) + 1}.csv"
                n = write_clean_csv(rows, dest)
                if n:
                    stats["files"].append(dest.name)
                    got += n
            stats["rows"] += got
            stats["errors"] += errs
            imap.store(mid, "+FLAGS", "\\Seen")
            _confirm(sender, subject, got, errs, send)
    finally:
        try:
            imap.logout()
        except Exception:
            pass
    return stats


def _confirm(to: str, subject: str, n: int, errors: list[str], send=None):
    from html import escape
    from .mailer import send_report
    send = send or send_report
    body = (f"<p>收到你的人工更正（{escape(subject)}）：<b>{n} 列</b>已存檔，下次蒐集與週報會套用，"
            "週報的「規格更新」會列出生效的項目。</p>")
    if errors:
        body += "<p>以下有問題，請修正後再回信：</p><ul>" + "".join(f"<li>{escape(e)}</li>" for e in errors[:30]) + "</ul>"
    try:
        send("[顯示器情報] 已收到人工更正" + ("（有格式錯誤）" if errors else ""), body, [], [to])
    except Exception:
        log.exception("更正確認信寄不出去（更正仍已存檔）")


def run(cfg: dict) -> dict:
    """給 collect／report 呼叫：任何錯誤都不往外丟。"""
    try:
        stats = fetch_corrections(cfg)
    except Exception as exc:
        log.warning("讀取 email 更正失敗（不影響其他流程）：%s", exc)
        return {"error": f"{type(exc).__name__}：{exc}"[:200]}
    if stats.get("files"):
        log.info("email 更正：%d 封信、%d 列，存成 %s", stats["messages"], stats["rows"], "、".join(stats["files"]))
    return stats
