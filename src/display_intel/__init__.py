"""舊套件名稱 display_intel。請改用 panel_radar。這個轉接會保留一個版本。"""

from __future__ import annotations

import importlib
import warnings

warnings.warn(
    "套件 display_intel 已改名為 panel_radar，請改用 panel_radar。"
    "舊名稱只保留一個版本，舊的 python -m display_intel 指令目前還能用。",
    DeprecationWarning,
    stacklevel=2,
)

_new = importlib.import_module("panel_radar")
__version__ = getattr(_new, "__version__", "0.1.0")
__path__ = list(getattr(_new, "__path__", []))  # 讓 display_intel.schema 等子模組仍找得到
__package__ = "display_intel"


def __getattr__(name: str):
    return getattr(_new, name)
