"""網頁版自己的 JSON 檔（面板填報 submissions.json、發想室 innovations.json）共用的寫法。

先把舊檔複製到備份資料夾（700，檔案 600，只留最新 keep 份），再寫暫存檔、os.replace 換上（不會寫一半），權限 600。
"""
from __future__ import annotations

import json
import os
import shutil
from datetime import datetime, timezone
from pathlib import Path


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def write_with_backups(path: Path, backups: Path, prefix: str, payload: dict, keep: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        backups.mkdir(exist_ok=True)
        os.chmod(backups, 0o700)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%f")
        dst = backups / f"{prefix}-{stamp}.json"
        shutil.copyfile(path, dst)
        os.chmod(dst, 0o600)
        for old in sorted(backups.glob(f"{prefix}-*.json"))[:-keep]:
            old.unlink()
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
