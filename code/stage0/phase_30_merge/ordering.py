from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

CHAPTER_RE = re.compile(r"第([0-9一二三四五六七八九十百零两]+)章")
VOLUME_RE = re.compile(r"([上中下])册|第([0-9一二三四五六七八九十百零两]+)册|卷([0-9一二三四五六七八九十百零两]+)")
TOPIC_RE = re.compile(r"专题([0-9一二三四五六七八九十百零两]+)")
ARABIC_RE = re.compile(r"\d+")
CHINESE_RE = re.compile(r"[一二三四五六七八九十百零两]+")

CHINESE_DIGITS = {
    "零": 0,
    "一": 1,
    "二": 2,
    "两": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
}


@dataclass(slots=True)
class OrderingDecision:
    path: Path
    sort_key: tuple[Any, ...]
    explicit_signature: tuple[Any, ...] | None
    details: dict[str, Any]


def order_pdfs(pdf_paths: list[Path]) -> tuple[list[Path] | None, str | None, list[dict[str, Any]]]:
    decisions = [_build_decision(path) for path in pdf_paths]
    explicit_signatures: dict[tuple[Any, ...], list[Path]] = {}
    for decision in decisions:
        if decision.explicit_signature is None:
            continue
        explicit_signatures.setdefault(decision.explicit_signature, []).append(decision.path)

    duplicates = [paths for paths in explicit_signatures.values() if len(paths) > 1]
    if duplicates:
        names = [", ".join(path.name for path in paths) for paths in duplicates]
        return None, f"Ambiguous ordering signals: {'; '.join(names)}", [decision.details for decision in decisions]

    ordered = [decision.path for decision in sorted(decisions, key=lambda item: item.sort_key)]
    return ordered, None, [decision.details for decision in decisions]


def _build_decision(path: Path) -> OrderingDecision:
    name = path.stem
    chapter_no = _match_number(CHAPTER_RE, name)
    volume_no = _match_volume(name)
    topic_no = _match_number(TOPIC_RE, name)
    arabic_numbers = tuple(int(item) for item in ARABIC_RE.findall(name))
    chinese_numbers = tuple(_parse_chinese_number(item) for item in CHINESE_RE.findall(name))
    natural_key = _natural_key(name)
    explicit_signature = None
    if chapter_no is not None or volume_no is not None or topic_no is not None or arabic_numbers or chinese_numbers:
        explicit_signature = (chapter_no, volume_no, topic_no, arabic_numbers, chinese_numbers)
    sort_key = (
        chapter_no if chapter_no is not None else 10**9,
        volume_no if volume_no is not None else 10**9,
        topic_no if topic_no is not None else 10**9,
        arabic_numbers or (10**9,),
        chinese_numbers or (10**9,),
        natural_key,
    )
    return OrderingDecision(
        path=path,
        sort_key=sort_key,
        explicit_signature=explicit_signature,
        details={
            "path": str(path),
            "chapter_no": chapter_no,
            "volume_no": volume_no,
            "topic_no": topic_no,
            "arabic_numbers": list(arabic_numbers),
            "chinese_numbers": list(chinese_numbers),
        },
    )


def _match_number(pattern: re.Pattern[str], text: str) -> int | None:
    match = pattern.search(text)
    if not match:
        return None
    for group in match.groups():
        if group:
            return _parse_maybe_number(group)
    return None


def _match_volume(text: str) -> int | None:
    match = VOLUME_RE.search(text)
    if not match:
        return None
    if match.group(1):
        return {"上": 1, "中": 2, "下": 3}[match.group(1)]
    for group in match.groups()[1:]:
        if group:
            return _parse_maybe_number(group)
    return None


def _parse_maybe_number(value: str) -> int:
    if value.isdigit():
        return int(value)
    return _parse_chinese_number(value)


def _parse_chinese_number(value: str) -> int:
    if not value:
        return 0
    if value.isdigit():
        return int(value)
    if value == "十":
        return 10
    total = 0
    current = 0
    for char in value:
        if char == "百":
            current = max(current, 1) * 100
            total += current
            current = 0
            continue
        if char == "十":
            current = max(current, 1) * 10
            total += current
            current = 0
            continue
        current += CHINESE_DIGITS.get(char, 0)
    return total + current


def _natural_key(text: str) -> tuple[Any, ...]:
    parts = re.split(r"(\d+)", text.lower())
    key: list[Any] = []
    for part in parts:
        if not part:
            continue
        if part.isdigit():
            key.append(int(part))
        else:
            key.append(part)
    return tuple(key)
