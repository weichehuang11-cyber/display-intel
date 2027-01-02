"""週報網頁存檔（只在本機產生，預設不公開）。

把資料庫裡「已寄出」的事件依寄出日期（台灣時間）分成一期一期，產生靜態網頁：
  index.html          期數列表＋全部期數的機型搜尋（搜尋在瀏覽器裡做，不連網）
  issue-YYYY-MM-DD.html 每一期的新機、規格更新、傳聞證實、傳聞、平台、面板廠、產業動態

隱私：這個 repo 是公開的，所以存檔只寫到 output/（已在 .gitignore），不放進 GitHub Pages、
不上傳成 Actions artifact、不寄信。網頁本身不載入任何外部檔案；只有「出處」連結指向原文網站。
"""

from __future__ import annotations

import hashlib
import json
import re
import logging
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from jinja2 import Environment, select_autoescape
from markupsafe import Markup

from . import derive, report
from .db import DB
from .schema import Confidence
from .zh import display_title, to_zh_tw

log = logging.getLogger(__name__)

TZ = ZoneInfo("Asia/Taipei")
KIND_LABEL = {"new": "新機", "updated": "規格更新", "rumor_confirmed": "傳聞證實", "rumor": "傳聞"}
SECTIONS = [("new", "新機"), ("updated", "規格更新"), ("rumor_confirmed", "傳聞證實"), ("rumor", "傳聞（未證實）")]


def safe_url(u: str | None) -> str:
    """只接受 http/https 連結，其他（javascript: 等）一律不當連結。"""
    u = (u or "").strip()
    return u if u.lower().startswith(("https://", "http://")) else ""


def issue_date(reported_at: str, cfg: dict | None = None) -> str:
    """這期的日期＝排程那天（config.slot_date：台灣時間往前推 12 小時）。DI-082：GitHub 排程延遲到週一凌晨才寄出，
    仍算週日那期，不會變成週一。"""
    from .config import slot_date
    dt = datetime.fromisoformat(reported_at)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=ZoneInfo("UTC"))
    return slot_date(cfg or {}, dt.astimezone(TZ)).strftime("%Y-%m-%d")


_SUBJ_DATE = re.compile(r"(20\d\d-\d\d-\d\d)")


def mail_dates(db: DB) -> dict[str, str]:
    """DI-082（12-29）：期別日期改成排程那天以前，延遲到週一凌晨寄出的信主旨寫的是週一。
    回傳 {網頁期別日期: 當時信件主旨上的日期}（只列兩者不同的）。主旨從 runs 表的 report 紀錄讀。"""
    out: dict[str, str] = {}
    try:
        rows = db.conn.execute("SELECT finished, started, stats FROM runs WHERE stage = 'report' ORDER BY id").fetchall()
    except Exception:
        return out
    for fin, start, stats in rows:
        try:
            subj = (json.loads(stats or "{}") or {}).get("subject") or ""
        except ValueError:
            continue
        m = _SUBJ_DATE.search(subj)
        at = fin or start
        if not m or not at:
            continue
        d = issue_date(at)
        if m.group(1) != d:
            out[d] = m.group(1)
    return out


def reported_events(db: DB) -> dict[str, list[dict]]:
    rows = db.conn.execute("SELECT * FROM events WHERE reported_at IS NOT NULL ORDER BY id").fetchall()
    out: dict[str, list[dict]] = {}
    for r in rows:
        e = dict(r) | {"payload": json.loads(r["payload"])}
        out.setdefault(issue_date(e["reported_at"]), []).append(e)
    return out


def _conf_label(code: str | None) -> str:
    try:
        return Confidence(code).label if code else ""
    except ValueError:
        return ""


def build_issue(db: DB, events: list[dict]) -> dict:
    """一期的內容。規則與週報一致：回溯資料、待確認（E）不列；同機型多個事件合併成一張。"""
    priority = {"rumor_confirmed": 3, "new": 2, "updated": 1}
    grouped: dict[str, dict] = {}
    for e in (e for e in events if e["category"] == "panel"):
        try:
            rec = report._current_record(db, e)
        except Exception:
            log.warning("存檔：事件 %s 的機型資料讀不到，略過", e.get("id"))
            continue
        g = grouped.setdefault(rec.key, {"rec": rec, "kind": e["kind"], "changes": {}, "skip": False, "watch_seed": False})
        if priority.get(e["kind"], 0) > priority.get(g["kind"], 0):
            g["kind"] = e["kind"]
        if e["payload"].get("tag") == "backfill":
            g["skip"] = True
        if e["kind"] == "new" and e["payload"].get("tag") == "watch":
            g["watch_seed"] = True  # 關注清單主動建檔的既有機型，週報不算新機，這裡也一樣
        g["changes"].update(e["payload"].get("changes") or {})
    sent = [datetime.fromisoformat(e["reported_at"]) for e in events if e.get("reported_at")]
    report.mark_not_new(db, grouped, max(sent) if sent else datetime.now(TZ))  # 與週報同規則（DI-016）
    sections = {k: [] for k, _ in SECTIONS}
    for g in grouped.values():
        rec = g["rec"]
        if g["skip"] or rec.confidence == Confidence.E or (g["kind"] == "new" and (g["watch_seed"] or g.get("not_new"))):
            continue
        kind = "rumor" if rec.confidence == Confidence.D and g["kind"] != "rumor_confirmed" else g["kind"]
        c = report.panel_card(rec, g["changes"] if kind != "new" else None)
        sections.setdefault(kind, []).append({
            "key": rec.key, "brand": c["brand"], "model": c["model"], "screen": c["screen"], "bright": c["bright"],
            "gamut": c["gamut"], "panel": c["panel"], "touch": c["touch"], "price": c["price"],
            "derived": c["derived"], "changes": c["changes"], "confidence": c["confidence"],
            "source_name": c["source_name"] or "", "source_url": safe_url(c["source_url"]), "kind": kind})
    for v in sections.values():
        v.sort(key=lambda c: (c["brand"].lower(), c["model"].lower()))
    keep = lambda e: (e.get("confidence") or "") != "E"
    platform = [{"vendor": e["payload"].get("vendor", ""), "tech": e["payload"].get("tech_name", ""),
                 "summary": to_zh_tw(e["payload"].get("summary", "")), "confidence": _conf_label(e.get("confidence")),
                 "source_name": e.get("source_name") or "", "source_url": safe_url(e.get("source_url"))}
                for e in events if e["category"] == "platform" and keep(e)]
    fab = []
    for e in events:
        if e["category"] != "fab" or not keep(e):
            continue
        fp, fst, _ = derive.clean_fab(e["payload"], e["kind"], e.get("created_at"))  # DI-022
        fab.append({"maker": report.canonical_maker(fp.get("maker") or ""), "site": fp.get("fab_site") or "",
                    "status": report.FAB_STATUS.get(fst, fst), "summary": to_zh_tw(fp.get("summary", "")),
                    "confidence": _conf_label(e.get("confidence")),
                    "source_name": e.get("source_name") or "", "source_url": safe_url(e.get("source_url"))})
    industry = []
    for e in events:
        if e["category"] != "industry" or not keep(e):
            continue
        shown, orig = display_title(e["payload"].get("title") or "", e["payload"].get("title_zh"))
        industry.append({"title": shown, "title_orig": orig, "note": to_zh_tw(e["payload"].get("note") or ""),
                         "confidence": _conf_label(e.get("confidence")),
                         "source_name": e.get("source_name") or "", "source_url": safe_url(e.get("source_url"))})
    counts = {k: len(v) for k, v in sections.items()} | {"platform": len(platform), "fab": len(fab), "industry": len(industry)}
    return {"sections": sections, "platform": platform, "fab": fab, "industry": industry, "counts": counts,
            "sent": sent_summary(db, events)}


CSS = """
body{font-family:system-ui,-apple-system,"PingFang TC","Microsoft JhengHei",sans-serif;margin:0;color:#1f2933;background:#f6f7f9;line-height:1.55}
main{max-width:980px;margin:0 auto;padding:16px}
h1{font-size:1.4rem;margin:.4em 0}h2{font-size:1.15rem;margin:1.4em 0 .5em;border-bottom:2px solid #d9e2ec;padding-bottom:4px}
a{color:#0b6bcb}.muted{color:#627d98;font-size:.9rem}
.issues{list-style:none;padding:0}.issues li{background:#fff;border:1px solid #d9e2ec;border-radius:8px;margin:6px 0;padding:10px 12px}
.card{background:#fff;border:1px solid #d9e2ec;border-radius:8px;padding:10px 12px;margin:8px 0}
.card b{font-size:1.02rem}.row{font-size:.92rem}.tag{display:inline-block;background:#e6f0fb;border-radius:4px;padding:0 6px;font-size:.8rem;margin-left:6px}
table{border-collapse:collapse;width:100%;background:#fff;font-size:.9rem}td,th{border:1px solid #d9e2ec;padding:6px;vertical-align:top;text-align:left}
input[type=search]{width:100%;font-size:1rem;padding:10px;border:1px solid #bcccdc;border-radius:8px;box-sizing:border-box}
#hits{list-style:none;padding:0}#hits li{background:#fff;border-bottom:1px solid #e4e7eb;padding:6px 10px}
nav{display:flex;gap:12px;flex-wrap:wrap;margin:8px 0}
"""

SEARCH_JS = """(function(){var d=JSON.parse(document.getElementById('data').textContent),q=document.getElementById('q'),out=document.getElementById('hits'),n=document.getElementById('n');
function norm(s){return String(s||'').toLowerCase()}
function run(){var t=norm(q.value).split(/\\s+/).filter(Boolean);out.textContent='';if(!t.length){n.textContent='';return}
var hits=d.filter(function(r){var s=norm(r.t);return t.every(function(w){return s.indexOf(w)>=0})}).slice(0,200);
n.textContent='找到 '+hits.length+' 筆'+(hits.length===200?'（只列前 200 筆）':'');
hits.forEach(function(r){var li=document.createElement('li'),a=document.createElement('a');a.href='issue-'+r.d+'.html';a.textContent=r.d+' '+r.k+'：'+r.n;li.appendChild(a);if(r.s){var sp=document.createElement('div');sp.className='muted';sp.textContent=r.s;li.appendChild(sp)}out.appendChild(li)})}
q.addEventListener('input',run)})();"""

HEAD = """<!doctype html><html lang="zh-Hant"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex,nofollow,noarchive"><meta name="referrer" content="no-referrer">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src {{ script_hash }}; base-uri 'none'; form-action 'none'">
<title>{{ title }}</title><style>{{ css }}</style></head><body><main>"""

INDEX = HEAD + """<h1>顯示器情報週報存檔</h1>
<p class="muted">共 {{ issues|length }} 期。只存在這台電腦，不公開。產生時間 {{ built }}（台灣時間）。</p>
<h2>搜尋全部期數</h2><input id="q" type="search" placeholder="輸入品牌、機型、面板廠或技術，例如：ASUS OLED 120Hz" aria-label="搜尋"><p id="n" class="muted"></p><ul id="hits"></ul>
<h2>每一期</h2><ul class="issues">{% for i in issues %}<li><a href="issue-{{ i.date }}.html">{{ i.date }}</a>
<span class="muted">新機 {{ i.counts.new }}・更新 {{ i.counts.updated }}・傳聞證實 {{ i.counts.rumor_confirmed }}・傳聞 {{ i.counts.rumor }}・平台 {{ i.counts.platform }}・面板廠 {{ i.counts.fab }}・產業 {{ i.counts.industry }}</span></li>
{% else %}<li>還沒有寄出過的週報。</li>{% endfor %}</ul>
<script id="data" type="application/json">{{ data_json }}</script><script>{{ search_js }}</script></main></body></html>"""

ISSUE = HEAD + """<nav><a href="index.html">← 全部期數</a>{% if prev %}<a href="issue-{{ prev }}.html">上一期 {{ prev }}</a>{% endif %}{% if next %}<a href="issue-{{ next }}.html">下一期 {{ next }}</a>{% endif %}</nav>
<h1>{{ date }} 週報</h1><p class="muted">規格以目前資料庫最新、已合併與人工更正後的內容為準；本期變更列出當期的「原本 → 現在」。之後的合併與更正會讓筆數和當時寄出的週報略有不同。</p>
{% for key, label in sections %}{% set cards = issue.sections[key] %}{% if cards %}<h2>{{ label }}（{{ cards|length }}）</h2>
{% for c in cards %}<div class="card"><b>{{ c.brand }} {{ c.model }}</b><span class="tag">{{ c.confidence }}</span>
{% for v in [c.screen, c.bright, c.gamut, c.panel, c.touch, c.price, c.derived] %}{% if v %}<div class="row">{{ v }}</div>{% endif %}{% endfor %}
{% if c.changes %}<div class="row">本期變更：{{ c.changes }}</div>{% endif %}
<div class="row muted">出處：{% if c.source_url %}<a href="{{ c.source_url }}" rel="noopener noreferrer" target="_blank">{{ c.source_name or "原文" }}</a>{% else %}{{ c.source_name }}{% endif %}</div></div>{% endfor %}{% endif %}{% endfor %}
{% macro src(r) %}{% if r.source_url %}<a href="{{ r.source_url }}" rel="noopener noreferrer" target="_blank">{{ r.source_name or "原文" }}</a>{% else %}{{ r.source_name }}{% endif %}{% endmacro %}
{% if issue.platform %}<h2>平台技術（{{ issue.platform|length }}）</h2><table><tr><th>廠商</th><th>技術</th><th>摘要</th><th>可信度</th><th>出處</th></tr>
{% for r in issue.platform %}<tr><td>{{ r.vendor }}</td><td>{{ r.tech }}</td><td>{{ r.summary }}</td><td>{{ r.confidence }}</td><td>{{ src(r) }}</td></tr>{% endfor %}</table>{% endif %}
{% if issue.fab %}<h2>面板廠與世代線（{{ issue.fab|length }}）</h2><table><tr><th>面板廠</th><th>廠區</th><th>狀態</th><th>摘要</th><th>可信度</th><th>出處</th></tr>
{% for r in issue.fab %}<tr><td>{{ r.maker }}</td><td>{{ r.site }}</td><td>{{ r.status }}</td><td>{{ r.summary }}</td><td>{{ r.confidence }}</td><td>{{ src(r) }}</td></tr>{% endfor %}</table>{% endif %}
{% if issue.industry %}<h2>產業動態（{{ issue.industry|length }}）</h2><table><tr><th>標題</th><th>重點</th><th>可信度</th><th>出處</th></tr>
{% for r in issue.industry %}<tr><td>{{ r.title }}{% if r.title_orig %}<div class="muted">原文：{{ r.title_orig }}</div>{% endif %}</td><td>{{ r.note }}</td><td>{{ r.confidence }}</td><td>{{ src(r) }}</td></tr>{% endfor %}</table>{% endif %}
{% if not issue.counts.values()|sum %}<p>這一期沒有可以列出的內容。</p>{% endif %}
</main></body></html>"""


def _script_hash(js: str) -> str:
    import base64
    return "'sha256-" + base64.b64encode(hashlib.sha256(js.encode("utf-8")).digest()).decode() + "'"


def _json_for_script(obj) -> str:
    # 放進 <script type="application/json">：把 < > & 轉成 \\u 形式，避免 </script> 提前結束
    return json.dumps(obj, ensure_ascii=False).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


def build_archive(db: DB, cfg: dict, out_dir: str | Path | None = None) -> Path:
    out = Path(out_dir) if out_dir else Path(cfg["report"]["output_dir"]) / "archive"
    out.mkdir(parents=True, exist_ok=True)
    env = Environment(autoescape=select_autoescape(default=True, default_for_string=True))
    by_date = reported_events(db)
    dates = sorted(by_date, reverse=True)
    issues, search = [], []
    built = {d: build_issue(db, by_date[d]) for d in dates}
    js_hash_none = "'none'"
    tpl_issue = env.from_string(ISSUE)
    for i, d in enumerate(dates):
        iss = built[d]
        issues.append({"date": d, "counts": iss["counts"]})
        for key, cards in iss["sections"].items():
            for c in cards:
                search.append({"d": d, "k": KIND_LABEL.get(key, key), "n": f'{c["brand"]} {c["model"]}'.strip(),
                               "s": c["screen"], "t": " ".join([c["brand"], c["model"], c["screen"], c["panel"], c["bright"], c["gamut"], c["touch"]])})
        for r in iss["platform"]:
            search.append({"d": d, "k": "平台", "n": f'{r["vendor"]} {r["tech"]}'.strip(), "s": r["summary"][:80],
                           "t": " ".join([r["vendor"], r["tech"], r["summary"]])})
        for r in iss["fab"]:
            search.append({"d": d, "k": "面板廠", "n": f'{r["maker"]} {r["site"]}'.strip(), "s": r["summary"][:80],
                           "t": " ".join([r["maker"], r["site"], r["status"], r["summary"]])})
        html = tpl_issue.render(title=f"{d} 週報存檔", css=Markup(CSS), script_hash=Markup(js_hash_none), date=d, issue=iss,
                                sections=SECTIONS, prev=dates[i + 1] if i + 1 < len(dates) else "",
                                next=dates[i - 1] if i > 0 else "")
        (out / f"issue-{d}.html").write_text(html, encoding="utf-8")
    index = env.from_string(INDEX).render(
        title="顯示器情報週報存檔", css=Markup(CSS), script_hash=Markup(_script_hash(SEARCH_JS)), issues=issues,
        built=datetime.now(TZ).strftime("%Y-%m-%d %H:%M"), data_json=Markup(_json_for_script(search)), search_js=Markup(SEARCH_JS))
    (out / "index.html").write_text(index, encoding="utf-8")
    log.info("週報存檔：%d 期，寫到 %s（只在本機，不公開）", len(dates), out.resolve())
    return out


def sent_new_count(sent: str) -> int | None:
    """DI-095 補修：從寄出時的主旨數字（「新機 132・更新 57…」）取出新機款數；沒有回 None。"""
    import re
    m = re.search(r"新機\s*(\d+)", sent or "")
    return int(m.group(1)) if m else None


def sent_summary(db: DB, events: list[dict]) -> str:
    """DI-095（12-29）：這一期寄出時信件主旨上的數字（例如「新機 132・更新 57・平台 1・產線 15・傳聞 0」）。
    網頁版每次用現在的資料和規則重算，數字會和當時寄出的不同；兩個都留著、標清楚。找不到寄出紀錄回空字串。"""
    sent = [e["reported_at"] for e in events if e.get("reported_at")]
    if not sent:
        return ""
    last = max(sent)
    try:
        row = db.conn.execute("SELECT stats FROM runs WHERE stage = 'report' AND finished >= ? ORDER BY finished LIMIT 1",
                              (last,)).fetchone()
    except Exception:
        return ""
    if not row:
        return ""
    try:
        subj = (json.loads(row[0] or "{}") or {}).get("subject") or ""
    except ValueError:
        return ""
    _, _, nums = subj.partition("｜")
    return nums.strip()[:120]
