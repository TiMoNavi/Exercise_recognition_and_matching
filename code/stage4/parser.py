from __future__ import annotations

import json
import re
from pathlib import Path

from stage1.json_io import read_json
from stage4.models import FigureAssetRef, MarkdownDocument, MarkdownLine, SourceRange

HTML_COMMENT_RE = re.compile(r"^\s*<!--\s*(\{.*\})\s*-->\s*$")
HEADING_RE = re.compile(r"^(#{1,4})\s+(.*\S)\s*$")
IMAGE_RE = re.compile(r"!\[(.*?)\]\((.*?)\)")
TOKEN_RE = re.compile(r"P\d+|T\d+|\d+(?:-\d+)?|[A-Za-z]+|[\u4e00-\u9fff]{1,}")


def parse_markdown_document(path: Path, *, source_relpath: str) -> MarkdownDocument:
    text = path.read_text(encoding="utf-8")
    raw_lines = text.splitlines()
    heading_stack: dict[int, str] = {}
    current_page_name: str | None = None
    current_page_no: int | None = None
    current_outline_id: str | None = None
    lines: list[MarkdownLine] = []

    for index, raw_line in enumerate(raw_lines, start=1):
        comment_payload = _parse_comment_payload(raw_line)
        if comment_payload is not None:
            current_page_name = _coerce_optional_str(comment_payload.get("page_name")) or current_page_name
            current_page_no = _coerce_optional_int(comment_payload.get("page_no")) or current_page_no
            if "outline_id" in comment_payload:
                current_outline_id = _coerce_optional_str(comment_payload.get("outline_id"))

        heading_match = HEADING_RE.match(raw_line.strip()) if comment_payload is None else None
        if heading_match:
            level = len(heading_match.group(1))
            title = heading_match.group(2).strip()
            heading_stack[level] = title
            for child_level in list(heading_stack.keys()):
                if child_level > level:
                    heading_stack.pop(child_level, None)

        image_match = IMAGE_RE.search(raw_line)
        lines.append(
            MarkdownLine(
                line_no=index,
                text=raw_line,
                heading_path=[heading_stack[level] for level in sorted(heading_stack)],
                page_name=current_page_name,
                page_no=current_page_no,
                outline_id=current_outline_id,
                comment_payload=comment_payload,
                image_alt=(image_match.group(1).strip() if image_match else ""),
                image_path=(image_match.group(2).strip() if image_match else ""),
            )
        )

    return MarkdownDocument(path=path, source_relpath=source_relpath, lines=lines)


def load_figure_assets(path: Path | None) -> list[FigureAssetRef]:
    if path is None or not path.exists():
        return []
    payload = read_json(path)
    if not isinstance(payload, list):
        return []
    assets: list[FigureAssetRef] = []
    for item in payload:
        if not isinstance(item, dict):
            continue
        relative_path = str(item.get("relative_path", "")).strip()
        if not relative_path:
            continue
        assets.append(
            FigureAssetRef(
                figure_id=str(item.get("figure_id", "")).strip(),
                doc_kind=str(item.get("doc_kind", "")).strip(),
                source_page_name=str(item.get("source_page_name", "")).strip(),
                source_page_no=_coerce_optional_int(item.get("source_page_no")),
                outline_id=_coerce_optional_str(item.get("outline_id")),
                label=str(item.get("label", "")).strip(),
                nearby_text=str(dict(item.get("anchor_payload", {})).get("nearby_text", "")).strip(),
                canonical_relpath="03_transcription/" + relative_path.replace("\\", "/"),
            )
        )
    return assets


def select_figure_relpaths(
    *,
    doc_kind: str,
    source_range: SourceRange,
    content_text: str,
    inline_paths: list[str],
    figure_assets: list[FigureAssetRef],
) -> list[str]:
    canonical_inline = [_canonical_relpath(path) for path in inline_paths if path]
    selected: list[str] = []
    seen: set[str] = set()
    for candidate in canonical_inline:
        if candidate and candidate not in seen:
            seen.add(candidate)
            selected.append(candidate)

    content_tokens = tokenize_for_overlap(content_text)
    scored_assets: list[tuple[float, str]] = []
    for asset in figure_assets:
        if asset.doc_kind != doc_kind:
            continue
        if source_range.page_no is not None and asset.source_page_no != source_range.page_no:
            continue
        score = 0.0
        if source_range.outline_id and asset.outline_id and source_range.outline_id == asset.outline_id:
            score += 1.0
        nearby_tokens = tokenize_for_overlap(f"{asset.label} {asset.nearby_text}")
        score += _token_overlap_ratio(content_tokens, nearby_tokens)
        if score <= 0.0:
            continue
        scored_assets.append((score, asset.canonical_relpath))

    scored_assets.sort(key=lambda item: item[0], reverse=True)
    for score, relpath in scored_assets:
        if score < 0.25 and selected:
            continue
        if relpath not in seen:
            seen.add(relpath)
            selected.append(relpath)
    return selected


def tokenize_for_overlap(text: str) -> set[str]:
    return {
        token.lower()
        for token in TOKEN_RE.findall(str(text or ""))
        if token and token.strip()
    }


def preview_relpath_from_canonical(canonical_relpath: str) -> str:
    canonical_relpath = canonical_relpath.replace("\\", "/").strip()
    if not canonical_relpath:
        return canonical_relpath
    if canonical_relpath.startswith("../"):
        return canonical_relpath
    return f"../{canonical_relpath}"


def question_markdown_relpath_for_preview(markdown_relpath: str) -> str:
    markdown_relpath = markdown_relpath.replace("\\", "/").strip()
    if not markdown_relpath:
        return markdown_relpath
    if markdown_relpath.startswith("../"):
        return markdown_relpath
    return f"../03_transcription/{markdown_relpath}"


def _canonical_relpath(raw_relpath: str) -> str:
    raw_relpath = str(raw_relpath or "").replace("\\", "/").strip()
    if not raw_relpath:
        return ""
    if raw_relpath.startswith("03_transcription/"):
        return raw_relpath
    return f"03_transcription/{raw_relpath}"


def _parse_comment_payload(raw_line: str) -> dict | None:
    match = HTML_COMMENT_RE.match(raw_line)
    if match is None:
        return None
    try:
        payload = json.loads(match.group(1))
    except json.JSONDecodeError:
        return None
    return payload if isinstance(payload, dict) else None


def _coerce_optional_int(value: object) -> int | None:
    try:
        return int(value) if value is not None and str(value).strip() else None
    except (TypeError, ValueError):
        return None


def _coerce_optional_str(value: object) -> str | None:
    text = str(value).strip()
    return text or None


def _token_overlap_ratio(left: set[str], right: set[str]) -> float:
    if not left or not right:
        return 0.0
    return len(left & right) / max(len(left), len(right))
