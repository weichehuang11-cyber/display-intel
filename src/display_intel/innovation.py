"""發想室（網頁 /innovation）：Freddy 自己的創新點子卡片。

隱私（Grok 目標單 12-25 第 6、10 節）：卡片只存在 NAS 的 web-state（innovations.json），
每次寫入前把舊檔複製到 innovations-backup/，留最新 20 份。不進 git、不進 data/intel.sqlite、不上雲端硬碟。
寫入一律先寫暫存檔再 os.replace（不會寫一半），權限 600。
"""
from __future__ import annotations

import csv
import io
import json
import os
import re
import shutil
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path

STAGES = ["想法", "評估中", "RFI 中", "提案", "暫停"]
FEAS = ["", "低", "中", "高"]
KEEP_BACKUPS = 20
MAX_CARDS = 500
LIMITS = {"title": 120, "hypothesis": 1500, "notes": 3000}
LIST_LIMITS = {"pains": (12, 200), "enablers": (12, 200), "rfi": (12, 300), "sources": (10, 500), "tags": (10, 30)}
FIELDS = ["id", "title", "pains", "enablers", "hypothesis", "feasibility", "rfi", "stage", "sources", "tags", "notes",
          "archived", "created", "updated"]
# 每週提示：依 ISO 週數輪流，加上策略分析雷達裡升溫的技術
PROMPTS = [
    "這週哪一則市場訊號，會讓你的下一個平台少一個痛點？",
    "有哪個面板規格，你一直接受「就是這樣」，其實可以問供應商能不能改？",
    "如果功耗預算再少 10%，顯示子系統要先犧牲哪一項？有沒有不用犧牲的做法？",
    "競品這週的新機裡，哪一個設計你想在下一次 RFI 問清楚？",
    "哪一個使用情境（戶外、會議、遊戲、創作）目前的面板最不夠好？",
    "有沒有一個 IC 或光學膜的新做法，可以同時改善兩個痛點？",
]


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def safe_source(s: str) -> str:
    """出處只收站內路徑（/ 開頭、不是 //）或 https 網址；其他（javascript:、http:、data:）一律丟掉。"""
    s = (s or "").strip()[:LIST_LIMITS["sources"][1]]
    if s.startswith("/") and not s.startswith("//") and "\\" not in s:
        return s
    if re.match(r"^https://[^\s/]+\.[^\s/]+", s):
        return s
    return ""


def _lines(v, n: int, width: int) -> list[str]:
    if isinstance(v, str):
        v = v.splitlines()
    if not isinstance(v, list):
        return []
    out = []
    for x in v:
        x = " ".join(str(x).split())[:width]
        if x and x not in out:
            out.append(x)
    return out[:n]


def clean(card: dict, old: dict | None = None) -> dict:
    """把網頁送來的卡片整理成固定欄位；看不懂的值換成空白，不丟例外。"""
    old = old or {}
    c = {"id": old.get("id") or uuid.uuid4().hex[:12]}
    for f, n in LIMITS.items():
        c[f] = str(card.get(f) or "").strip()[:n]
    for f, (n, w) in LIST_LIMITS.items():
        c[f] = _lines(card.get(f), n, w)
    c["sources"] = [s for s in (safe_source(x) for x in c["sources"]) if s]
    c["stage"] = card.get("stage") if card.get("stage") in STAGES else STAGES[0]
    c["feasibility"] = card.get("feasibility") if card.get("feasibility") in FEAS else ""
    c["archived"] = bool(old.get("archived"))
    c["created"] = old.get("created") or now_iso()
    c["updated"] = now_iso()
    return c


class Store:
    def __init__(self, root: Path):
        self.path = root / "innovations.json"
        self.backups = root / "innovations-backup"
        self.lock = threading.RLock()

    def cards(self) -> list[dict]:
        with self.lock:
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return []
            return [c for c in (data.get("cards") if isinstance(data, dict) else []) or [] if isinstance(c, dict) and c.get("id")]

    def get(self, cid: str) -> dict | None:
        return next((c for c in self.cards() if c["id"] == cid), None)

    def _write(self, cards: list[dict]):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.exists():
            self.backups.mkdir(exist_ok=True)
            os.chmod(self.backups, 0o700)
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%f")
            dst = self.backups / f"innovations-{stamp}.json"
            shutil.copyfile(self.path, dst)
            os.chmod(dst, 0o600)
            for old in sorted(self.backups.glob("innovations-*.json"))[:-KEEP_BACKUPS]:
                old.unlink()
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps({"version": 1, "cards": cards}, ensure_ascii=False, indent=1), encoding="utf-8")
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.path)

    def save(self, card: dict) -> dict:
        with self.lock:
            cards = self.cards()
            cid = str(card.get("id") or "")
            old = next((c for c in cards if c["id"] == cid), None) if cid else None
            if cid and old is None:
                raise ValueError("找不到這張卡片")
            if old is None and len(cards) >= MAX_CARDS:
                raise ValueError(f"卡片最多 {MAX_CARDS} 張，先封存或刪掉舊的")
            c = clean(card, old)
            if not c["title"]:
                raise ValueError("請寫標題")
            cards = [c if x["id"] == c["id"] else x for x in cards] if old else cards + [c]
            self._write(cards)
            return c

    def archive(self, cid: str, on: bool) -> dict:
        with self.lock:
            cards = self.cards()
            c = next((x for x in cards if x["id"] == cid), None)
            if c is None:
                raise ValueError("找不到這張卡片")
            c["archived"], c["updated"] = bool(on), now_iso()
            self._write(cards)
            return c

    def import_cards(self, incoming) -> dict:
        """匯入 JSON（匯出的格式，或卡片清單）。同 id 覆蓋、新的加上；每張都重新整理過。"""
        if isinstance(incoming, dict):
            incoming = incoming.get("cards")
        if not isinstance(incoming, list):
            raise ValueError("看不懂這個檔案：要有 cards 清單")
        with self.lock:
            cards = self.cards()
            by_id = {c["id"]: c for c in cards}
            added = replaced = skipped = 0
            for raw in incoming[:MAX_CARDS]:
                if not isinstance(raw, dict) or not str(raw.get("title") or "").strip():
                    skipped += 1
                    continue
                cid = re.sub(r"[^0-9a-f]", "", str(raw.get("id") or "").lower())[:12]
                old = by_id.get(cid)
                c = clean(raw, old or ({"id": cid, "created": raw.get("created")} if cid else None))
                c["archived"] = bool(raw.get("archived"))
                if old:
                    replaced += 1
                elif len(by_id) >= MAX_CARDS:
                    skipped += 1
                    continue
                else:
                    added += 1
                by_id[c["id"]] = c
            self._write(list(by_id.values()))
            return {"added": added, "replaced": replaced, "skipped": skipped}


def matrix(cards: list[dict], top: int = 8) -> dict:
    """痛點 × 使能技術：每格有幾張卡片同時寫了這兩項。"""
    def freq(field):
        n: dict[str, int] = {}
        for c in cards:
            for x in c.get(field) or []:
                n[x] = n.get(x, 0) + 1
        return [k for k, _ in sorted(n.items(), key=lambda kv: (-kv[1], kv[0]))[:top]]
    pains, ens = freq("pains"), freq("enablers")
    cells = {p: {e: sum(1 for c in cards if p in (c.get("pains") or []) and e in (c.get("enablers") or [])) for e in ens}
             for p in pains}
    return {"pains": pains, "enablers": ens, "cells": cells}


def prompts(week: int, rising: list[str]) -> list[str]:
    out = [PROMPTS[week % len(PROMPTS)], PROMPTS[(week + 3) % len(PROMPTS)]]
    for t in rising[:2]:
        out.append(f"{t} 這陣子被提到的次數在增加：如果用在你的下一個平台，會解掉哪一個痛點？")
    return out


def _cell(v: str) -> str:
    v = str(v)
    return "'" + v if re.match(r"^[=+\-@\t\r]", v) else v  # Excel 公式注入


def to_csv(cards: list[dict]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["標題", "階段", "可行性", "痛點", "使能技術", "假設", "RFI 問題", "出處", "標籤", "封存", "建立", "更新", "id"])
    for c in cards:
        w.writerow([_cell(x) for x in [c["title"], c["stage"], c["feasibility"], "；".join(c["pains"]), "；".join(c["enablers"]),
                                       c["hypothesis"], "；".join(c["rfi"]), " ".join(c["sources"]), "、".join(c["tags"]),
                                       "是" if c["archived"] else "", c["created"], c["updated"], c["id"]]])
    return "\ufeff" + buf.getvalue()


def to_md(cards: list[dict]) -> str:
    out = ["# 發想室匯出", ""]
    for c in cards:
        out += [f"## {c['title']}{'（已封存）' if c['archived'] else ''}", "",
                f"- 階段：{c['stage']}　可行性：{c['feasibility'] or '—'}　標籤：{'、'.join(c['tags']) or '—'}",
                f"- 痛點：{'；'.join(c['pains']) or '—'}", f"- 使能技術：{'；'.join(c['enablers']) or '—'}",
                f"- 假設：{c['hypothesis'] or '—'}"]
        out += [f"- RFI：{q}" for q in c["rfi"]] + [f"- 出處：{s}" for s in c["sources"]]
        if c["notes"]:
            out += ["", c["notes"]]
        out += [f"- 建立 {c['created']}，更新 {c['updated']}", ""]
    return "\n".join(out)
