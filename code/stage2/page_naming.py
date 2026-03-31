from __future__ import annotations

import re
from pathlib import Path

CATALOGUE_PAGE_RE = re.compile(r"^(?P<prefix>.+_)?page_(?P<page_no>-?\d+)\.png$", re.IGNORECASE)


def parse_catalogue_page_number(name: str) -> int:
    match = CATALOGUE_PAGE_RE.fullmatch(name)
    if match is None:
        raise ValueError(f"Unsupported catalogue page filename: {name}")
    return int(match.group("page_no"))


def try_parse_catalogue_page_number(name: str) -> int | None:
    match = CATALOGUE_PAGE_RE.fullmatch(name)
    if match is None:
        return None
    return int(match.group("page_no"))


def catalogue_page_sort_key(path: Path | str) -> tuple[int, str]:
    name = path.name if isinstance(path, Path) else Path(path).name
    parsed = try_parse_catalogue_page_number(name)
    if parsed is None:
        return (10**9, name.lower())
    return (parsed, name.lower())
