"""舊指令 python -m display_intel。請改用 python -m panel_radar。"""

from __future__ import annotations

import sys

from panel_radar.__main__ import main

if __name__ == "__main__":
    sys.exit(main())
