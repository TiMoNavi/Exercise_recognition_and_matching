from __future__ import annotations

import sys
from pathlib import Path


def bootstrap() -> None:
    code_root = Path(__file__).resolve().parents[1]
    if str(code_root) not in sys.path:
        sys.path.insert(0, str(code_root))
