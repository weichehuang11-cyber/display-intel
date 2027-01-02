"""用 email 送人工更正（11/30 使用者回饋：上傳到 GitHub 太麻煩）。

使用方式：回覆週報 email（主旨要以 Re:／回覆： 開頭，或含「更正」）給寄報告的 Gmail 帳號，附上改好的 Excel／CSV。
每次蒐集與產生週報前：
1. 用同一組 SMTP_USER／SMTP_PASSWORD（Gmail 應用程式密碼）以 IMAP 讀收件匣裡「未讀」的信
2. 只接受寄件人是 SMTP_USER 或 REPORT_RECIPIENTS，而且最上面那筆 Authentication-Results
   的驗證伺服器識別名稱（authserv-id）是收信方。SPF（Sender Policy Framework，寄件網域授權哪些主機可發信）
   或 DKIM（DomainKeys Identified Mail，寄件網域的數位簽章）須為 pass，且與 From 網域相同或為子網域對齊；
   若有 DMARC（Domain-based Message Authentication, Reporting and Conformance，依 From 網域檢查對齊）pass 則優先採用。
   對不上、識別名稱不符，或沒有這筆標頭，都視為未驗證。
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


# 只收「回覆週報」（Re:／回覆：…面板雷達…）或主旨含「更正」的信；系統自己寄出的週報（寄件帳號也收到副本時）不算
# 舊主旨「顯示器情報」保留一個版本，回覆上一期週報仍收得到
SUBJECT_RE = re.compile(r"^\s*((re|回覆|答覆|fw|fwd|轉寄)\s*[:：].*(面板雷達|顯示器情報)|.*更正)", re.I)
OWN_SUBJECT_RE = re.compile(r"^\s*\[(面板雷達|顯示器情報)\]\s*(已收到人工更正|執行失敗通知)")
ATTACH_EXT = (".xlsx", ".csv")
# 收信方寫在 Authentication-Results 最前面的識別名稱。這是郵件伺服器的名字，不是任何人的信箱地址。
TRUSTED_AUTHSERV_ID = "mx.google.com"
_AUTHSERV_RE = re.compile(r"([A-Za-z0-9.-]+)(?:\s+\d+)?\s*;?\s*(.*)\Z", re.S)
_METHOD_RE = re.compile(r"\s*([A-Za-z0-9]+)\s*=\s*([A-Za-z0-9]+)\b\s*(.*)\Z", re.S)
_PROP_RE = re.compile(r"([A-Za-z0-9]+)\.([A-Za-z0-9]+)\s*=\s*(\"(?:\\.|[^\"])*\"|\S+)")


def _decode(v) -> str:
    try:
        return str(make_header(decode_header(v or "")))
    except Exception:
        return str(v or "")


def allowed_senders() -> set[str]:
    out = {(env("SMTP_USER") or "").strip().lower()}
    out |= {x.strip().lower() for x in (env("REPORT_RECIPIENTS") or "").split(",") if x.strip()}
    return {x for x in out if x}


def _strip_comments(text: str) -> str:
    """去掉標頭裡括號註解。註解裡的 pass 不算驗證結果。"""
    out = []
    quote = False
    depth = 0
    i = 0
    while i < len(text):
        ch = text[i]
        if quote:
            out.append(ch)
            if ch == "\\" and i + 1 < len(text):
                out.append(text[i + 1])
                i += 2
                continue
            if ch == '"':
                quote = False
            i += 1
            continue
        if ch == '"':
            quote = True
            out.append(ch)
            i += 1
            continue
        if ch == "(":
            depth += 1
            i += 1
            continue
        if ch == ")" and depth:
            depth -= 1
            i += 1
            continue
        if depth == 0:
            out.append(ch)
        i += 1
    return "".join(out)


def _split_semi(text: str) -> list[str]:
    parts, buf, quote = [], [], False
    i = 0
    while i < len(text):
        ch = text[i]
        if quote and ch == "\\" and i + 1 < len(text):
            buf.append(ch)
            buf.append(text[i + 1])
            i += 2
            continue
        if ch == '"':
            quote = not quote
        if ch == ";" and not quote:
            parts.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
        i += 1
    parts.append("".join(buf))
    return parts


def _auth_props(rest: str) -> dict[str, str]:
    out = {}
    for m in _PROP_RE.finditer(rest or ""):
        raw = m.group(3)
        if len(raw) >= 2 and raw[0] == '"' and raw[-1] == '"':
            raw = raw[1:-1].replace('\\"', '"')
        out[f"{m.group(1).lower()}.{m.group(2).lower()}"] = raw
    return out


def _parse_auth_results(value: str) -> tuple[str, list[dict]]:
    """回傳 (authserv-id 小寫, [{method, result, props}, ...])。只解析一筆標頭。"""
    text = _strip_comments(str(value or "")).strip()
    m = _AUTHSERV_RE.match(text)
    if not m:
        return "", []
    results = []
    for part in _split_semi(m.group(2)):
        mm = _METHOD_RE.match(part)
        if not mm:
            continue
        results.append({"method": mm.group(1).lower(), "result": mm.group(2).lower(), "props": _auth_props(mm.group(3))})
    return m.group(1).lower(), results


def _domain_of(value: str) -> str:
    v = (value or "").strip()
    if len(v) >= 2 and v[0] == '"' and v[-1] == '"':
        v = v[1:-1]
    v = v.strip().strip("<>").lower().rstrip(".")
    if v.startswith("@"):
        v = v[1:]
    elif "@" in v:
        v = v.rsplit("@", 1)[1]
    if not v or not re.fullmatch(r"[a-z0-9.-]+", v) or ".." in v or v.startswith("."):
        return ""
    return v


def _domains_aligned(from_domain: str, other: str) -> bool:
    """From 網域與驗證網域相同，或其中一個是另一個的子網域。"""
    a, b = _domain_of(from_domain), _domain_of(other)
    if not a or not b:
        return False
    return a == b or a.endswith("." + b) or b.endswith("." + a)


def _dmarc_pass(results: list[dict], from_domain: str) -> bool:
    for r in results:
        if r["method"] != "dmarc" or r["result"] != "pass":
            continue
        hf = r["props"].get("header.from", "")
        if not hf or _domains_aligned(from_domain, hf):
            return True
    return False


def _aligned_pass(results: list[dict], from_domain: str) -> bool:
    for r in results:
        if r["result"] != "pass":
            continue
        if r["method"] == "spf" and _domains_aligned(from_domain, r["props"].get("smtp.mailfrom", "")):
            return True
        if r["method"] == "dkim" and any(_domains_aligned(from_domain, r["props"].get(k, "")) for k in ("header.d", "header.i")):
            return True
    return False


def authenticated(msg) -> bool:
    """只信任最上面一筆 Authentication-Results，且 authserv-id 必須是收信方。
    SPF 或 DKIM 為 pass 時，From 網域還要與 smtp.mailfrom 或 header.d／header.i 對齊。
    同一筆裡若有 DMARC pass，優先採用。沒有標頭、識別名稱不符、或對不上，都視為未驗證。
    較下面的 Authentication-Results 與 ARC-Authentication-Results 不採用。"""
    headers = msg.get_all("Authentication-Results") or []
    if not headers:
        return False
    authserv, results = _parse_auth_results(headers[0])
    if authserv != TRUSTED_AUTHSERV_ID or not results:
        return False
    from_domain = _domain_of(parseaddr(msg.get("From") or "")[1])
    if not from_domain:
        return False
    if _dmarc_pass(results, from_domain):
        return True
    return _aligned_pass(results, from_domain)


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
        send("[面板雷達] 已收到人工更正" + ("（有格式錯誤）" if errors else ""), body, [], [to])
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
