from __future__ import annotations

import re
from pathlib import Path

PAGE_FILE_RE = re.compile(r"^page_(-?\d+)\.png$", re.IGNORECASE)


def format_page_number(page_no: int) -> str:
    if page_no < 0:
        return f"-{abs(page_no):04d}"
    return f"{page_no:04d}"


def build_page_filename(page_no: int) -> str:
    return f"page_{format_page_number(page_no)}.png"


def parse_page_number(name: str) -> int:
    match = PAGE_FILE_RE.fullmatch(name)
    if not match:
        raise ValueError(f"Unsupported page filename: {name}")
    return int(match.group(1))


def try_parse_page_number(name: str) -> int | None:
    match = PAGE_FILE_RE.fullmatch(name)
    if match is None:
        return None
    return int(match.group(1))


def page_sort_key(path: Path | str) -> tuple[int, str]:
    name = path.name if isinstance(path, Path) else Path(path).name
    parsed = try_parse_page_number(name)
    if parsed is None:
        return (10**9, name.lower())
    return (parsed, name.lower())
