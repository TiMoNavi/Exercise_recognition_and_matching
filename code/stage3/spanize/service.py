from __future__ import annotations

from dataclasses import dataclass
import re


MAX_SPAN_SUMMARY_CHARS = 80
MAX_NORMALIZED_SPAN_CHARS = 96
MAX_SENTENCES_PER_SPAN = 2
_MARKER_RE = re.compile(r"[①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳]|（\d+）|\(\d+\)|\d+[\.、]")
_DISPLAY_MATH_RE = re.compile(r"\$\$.*?\$\$", re.DOTALL)


@dataclass(slots=True)
class MarkdownSpan:
    span_index: int
    text: str
    normalized_text: str
    summary: str

    @property
    def block_index(self) -> int:
        return self.span_index


def split_markdown_spans(markdown: str) -> list[MarkdownSpan]:
    normalized_markdown = str(markdown or "").replace("\r\n", "\n").strip()
    if not normalized_markdown:
        return []
    paragraphs = [item.strip() for item in re.split(r"\n\s*\n+", normalized_markdown) if item.strip()]
    if not paragraphs:
        paragraphs = [normalized_markdown]
    span_texts: list[str] = []
    for paragraph in paragraphs:
        span_texts.extend(_split_paragraph(paragraph))
    merged = _merge_display_math_spans(span_texts)
    return [_make_span(index, text) for index, text in enumerate(merged) if str(text or "").strip()]


def _split_paragraph(paragraph: str) -> list[str]:
    marker_starts = _find_marker_starts(paragraph)
    if len(marker_starts) <= 1:
        return _split_long_segment(paragraph)
    segments: list[str] = []
    for idx, start in enumerate(marker_starts):
        end = marker_starts[idx + 1] if idx + 1 < len(marker_starts) else len(paragraph)
        segment = paragraph[start:end].strip()
        if not segment:
            continue
        segments.extend(_split_long_segment(segment))
    return segments


def _find_marker_starts(text: str) -> list[int]:
    protected = _protected_ranges(text)
    starts = [0]
    for match in _MARKER_RE.finditer(text):
        start = match.start()
        if start <= 0 or _in_protected_range(start, protected):
            continue
        token = match.group(0)
        if token and token[0] in "①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳" and text[start - 1].isspace():
            starts.append(start)
            continue
        check = start - 1
        while check >= 0 and text[check].isspace():
            check -= 1
        if check < 0:
            continue
        if text[check] in {"\n", "。", "！", "？", "；", ":", "："}:
            starts.append(start)
            continue
        if _follows_protected_block(check, protected):
            starts.append(start)
    return sorted(set(starts))


def _split_long_segment(text: str) -> list[str]:
    stripped = text.strip()
    if not stripped:
        return []
    protected = _protected_ranges(stripped)
    sentence_ends = _find_sentence_endings(stripped, protected)
    if not sentence_ends:
        return [stripped]
    sentence_pieces: list[str] = []
    start = 0
    for boundary in sentence_ends:
        piece = stripped[start:boundary].strip()
        if piece:
            sentence_pieces.append(piece)
        start = boundary
    tail = stripped[start:].strip()
    if tail:
        sentence_pieces.append(tail)
    if len(sentence_pieces) <= 1 and len(_normalize_for_match(stripped)) <= MAX_NORMALIZED_SPAN_CHARS:
        return [stripped]
    spans: list[str] = []
    current: list[str] = []
    for piece in sentence_pieces:
        if not current:
            current = [piece]
            continue
        joined = " ".join(current + [piece]).strip()
        if (
            len(current) >= MAX_SENTENCES_PER_SPAN
            or len(_normalize_for_match(joined)) > MAX_NORMALIZED_SPAN_CHARS
        ):
            spans.append(" ".join(current).strip())
            current = [piece]
            continue
        current.append(piece)
    if current:
        spans.append(" ".join(current).strip())
    return spans or [stripped]


def _merge_display_math_spans(spans: list[str]) -> list[str]:
    merged: list[str] = []
    for span in spans:
        text = str(span or "").strip()
        if not text:
            continue
        if _is_display_math_only(text) and merged:
            merged[-1] = merged[-1].rstrip() + "\n\n" + text
            continue
        merged.append(text)
    return merged


def _is_display_math_only(text: str) -> bool:
    stripped = str(text or "").strip()
    return bool(stripped) and bool(_DISPLAY_MATH_RE.fullmatch(stripped))


def _find_sentence_endings(text: str, protected: list[tuple[int, int]]) -> list[int]:
    boundaries: list[int] = []
    for index, char in enumerate(text):
        if _in_protected_range(index, protected):
            continue
        if char in {"。", "！", "？", "；"}:
            boundaries.append(index + 1)
    return boundaries


def _protected_ranges(text: str) -> list[tuple[int, int]]:
    return [(match.start(), match.end()) for match in _DISPLAY_MATH_RE.finditer(text)]


def _in_protected_range(index: int, ranges: list[tuple[int, int]]) -> bool:
    for start, end in ranges:
        if start <= index < end:
            return True
    return False


def _follows_protected_block(index: int, ranges: list[tuple[int, int]]) -> bool:
    for start, end in ranges:
        if start <= index < end:
            return True
    return False


def _make_span(span_index: int, text: str) -> MarkdownSpan:
    stripped = str(text or "").strip()
    summary = re.sub(r"\s+", " ", stripped)
    if len(summary) > MAX_SPAN_SUMMARY_CHARS:
        summary = summary[: MAX_SPAN_SUMMARY_CHARS - 3].rstrip() + "..."
    return MarkdownSpan(
        span_index=span_index,
        text=stripped,
        normalized_text=_normalize_for_match(stripped),
        summary=summary,
    )


def _normalize_for_match(text: str) -> str:
    cleaned = re.sub(r"[`*_>#~\-\[\]{}()!]", "", str(text or ""))
    kept: list[str] = []
    for char in cleaned:
        if char.isspace():
            continue
        if char.isalnum():
            kept.append(char.lower())
            continue
        codepoint = ord(char)
        if 0x4E00 <= codepoint <= 0x9FFF:
            kept.append(char)
    return "".join(kept)
