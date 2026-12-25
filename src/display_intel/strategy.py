"""策略分析（網頁 /strategy）：從市場訊號用固定規則算出 So What、趨勢雷達、供應商動態，再讀取捨矩陣草稿。

全部程式計算，不經 AI。So What 的「影響」與「建議動作」是固定句型的推論，頁面上標明「推論，待你判斷」；
「訊號」一欄一定是資料庫裡的事件，附出處。取捨矩陣只讀 config/tradeoff.yaml，只放有公開出處的判斷。
"""
from __future__ import annotations

from pathlib import Path

import yaml

from .signals import _hit

# 趨勢雷達：技術 → 關鍵字（英文整字比對，中文直接找）
RADAR = [
    ("Tandem OLED", ["tandem", "雙層 oled", "疊層"]),
    ("LTPO", ["ltpo"]),
    ("CoE（無偏光片）", ["coe", "color filter on encapsulation", "polarizer-less", "無偏光", "pol-less"]),
    ("Oxide／IGZO", ["oxide", "igzo", "氧化物"]),
    ("Mini-LED", ["mini-led", "miniled", "mini led"]),
    ("eDP 1.5／PSR／Panel Replay", ["edp 1.5", "edp1.5", "psr", "psr2", "panel replay", "panel self-refresh"]),
    ("低反射／防窺", ["low reflection", "anti-reflection", "anti-reflective", "低反射", "抗反射", "privacy", "防窺"]),
    ("觸控 in-cell／on-cell", ["in-cell", "on-cell", "incell", "oncell"]),
]


def _match(words: list[str], s: dict) -> bool:
    return any(_hit(w, s["x"]) for w in words)


def stage_of(hits: list[dict]) -> str:
    """依證據種類推階段（推論）：有面板廠量產消息＝量產；3 款以上機型＝已有機種；只有平台／產業＝發表／早期。"""
    if any(s["cat"] == "fab" and s.get("fab_status") == "mass_production" for s in hits):
        return "量產"
    if len({s.get("brand_model") for s in hits if s["cat"] == "panel"}) >= 3:
        return "已有機種"
    if any(s["cat"] == "panel" for s in hits):
        return "少數機種"
    return "發表／早期" if hits else "—"


def radar(market: list[dict]) -> list[dict]:
    out = []
    for name, words in RADAR:
        hits = [s for s in market if s["age"] <= 90 and _match(words, s)]
        brands = sorted({s["brand"] for s in hits if s.get("brand")}, key=str.lower)
        first = min((s["date"] for s in hits), default="")
        out.append({"name": name, "q": words[0], "d7": sum(1 for s in hits if s["age"] <= 7),
                    "d30": sum(1 for s in hits if s["age"] <= 30),
                    "prev30": sum(1 for s in hits if 30 < s["age"] <= 60), "d90": len(hits),
                    "brands": brands[:6], "more_brands": max(0, len(brands) - 6), "first": first, "stage": stage_of(hits)})
    return out


def suppliers(market: list[dict]) -> list[dict]:
    """面板廠近 30／90 天的產線消息，依 30 天則數排序。"""
    g: dict[str, dict] = {}
    for s in market:
        if s["cat"] != "fab" or s["age"] > 90 or not s["supplier"]:
            continue
        x = g.setdefault(s["supplier"], {"name": s["supplier"], "d30": 0, "d90": 0, "srcs": set(), "latest": s})
        x["d90"] += 1
        x["d30"] += s["age"] <= 30
        x["srcs"].add(s["src"])
        if s["iso"] > x["latest"]["iso"]:
            x["latest"] = s
    rows = [x | {"srcs": len(x["srcs"])} for x in g.values()]
    return sorted(rows, key=lambda x: (-x["d30"], -x["d90"], x["name"].lower()))


def so_what(market: list[dict], rad: list[dict], sup: list[dict]) -> list[dict]:
    """3～5 則「訊號 → 影響 → 建議動作」。訊號是事實（附出處），影響和建議是固定句型的推論。"""
    out = []
    rising = sorted([r for r in rad if r["d30"] >= 2 and r["d30"] > r["prev30"]], key=lambda r: (-(r["d30"] - r["prev30"]), r["name"]))
    for r in rising[:2]:
        ex = next((s for s in market if s["age"] <= 30 and _match(dict(RADAR)[r["name"]], s) and s["url"]), None)
        out.append({"signal": f"{r['name']} 近 30 天 {r['d30']} 則，前 30 天 {r['prev30']} 則" +
                              (f"；相關品牌：{'、'.join(r['brands'][:4])}" if r["brands"] else ""),
                    "impact": f"{r['name']} 被提到的次數在增加，可能進入下一代機種的選項（推論）。",
                    "action": f"看一下雷達表的機型與出處，決定要不要把 {r['name']} 列進下一次的供應商 RFI 或規格比較。",
                    "src": ex["src"] if ex else "", "url": ex["url"] if ex else "",
                    "more": f"/signals?days=30&q={r['q']}"})
    if sup and sup[0]["d30"]:
        s0 = sup[0]
        lt = s0["latest"]
        out.append({"signal": f"{s0['name']} 近 30 天 {s0['d30']} 則產線消息（{s0['srcs']} 個來源）；最新：{lt['title']}",
                    "impact": "這家面板廠的產能或時程在變，可能影響報價與交期（推論）。",
                    "action": f"確認 {s0['name']} 相關機種的量產時程與第二供應商是否需要準備。",
                    "src": lt["src"], "url": lt["url"], "more": f"/signals?cat=fab&days=30&sup={s0['name']}"})
    plat = next((s for s in market if s["cat"] == "platform" and s["age"] <= 30 and s["conf"] in "AB"), None) \
        or next((s for s in market if s["cat"] == "platform" and s["age"] <= 30), None)
    if plat:
        out.append({"signal": f"平台技術：{plat['title']}（{plat['conf']}）", "impact": "平台端的顯示功能有新消息，面板規格與驗證項目可能要跟著調（推論）。",
                    "action": "對照平台適配性表，看現有面板是否支援，必要時向面板廠確認。",
                    "src": plat["src"], "url": plat["url"], "more": "/signals?cat=platform&days=30"})
    conf = next((s for s in market if s["cat"] == "panel" and s["age"] <= 30 and s["title"].startswith("傳聞證實")), None)
    if conf and len(out) < 5:
        out.append({"signal": conf["title"], "impact": "原本的傳聞已被可信來源證實，競品規格可以當成已知（推論）。",
                    "action": "把這款機型加入關注或並排比較，看規格差距。", "src": conf["src"], "url": conf["url"],
                    "more": conf["link"] or "/signals?cat=panel&days=30"})
    return out[:5]


def load_tradeoff(path: Path) -> dict:
    """讀取捨矩陣草稿。格式錯誤或沒有出處的列不顯示。"""
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return {"axes": [], "rows": [], "note": "", "error": True}
    axes = [str(a) for a in (data.get("axes") or []) if a][:8]
    rows = []
    for r in data.get("rows") or []:
        if not isinstance(r, dict) or not r.get("tech"):
            continue
        srcs = [s for s in (r.get("sources") or []) if isinstance(s, str) and s.startswith("https://")]
        if not srcs:
            continue  # 規則：沒有公開出處的判斷不顯示
        rows.append({"tech": str(r["tech"]), "cells": {a: str((r.get("scores") or {}).get(a, "")) for a in axes},
                     "sources": srcs[:4], "status": str(r.get("status") or "待確認")})
    return {"axes": axes, "rows": rows, "note": str(data.get("note") or ""), "error": False}


def build(market: list[dict], tradeoff: dict) -> dict:
    rad = radar(market)
    sup = suppliers(market)
    return {"so_what": so_what(market, rad, sup), "radar": rad, "suppliers": sup[:15], "tradeoff": tradeoff}
