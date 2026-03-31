from __future__ import annotations

import sys
from pathlib import Path


def bootstrap() -> None:
    code_root = Path(__file__).resolve().parents[1]
    code_root_str = str(code_root)
    if code_root_str not in sys.path:
        sys.path.insert(0, code_root_str)
