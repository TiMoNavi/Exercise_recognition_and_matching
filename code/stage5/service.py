from __future__ import annotations

import re
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from stage1.json_io import read_json
from stage4.models import SourceRange
from stage4.parser import parse_markdown_document
from stage4.state import atomic_write_json, atomic_write_text
from stage5.models import Stage5Context
from stage5.render import build_export_payload, render_preview

IMAGE_RE = re.compile(r"!\[(.*?)\]\((.*?)\)")


def run_stage5(*, output_dir: Path) -> dict[str, object]:
    started_at = _utc_now_iso()
    context = _build_context(output_dir.resolve())
    copied_transcription_items = _copy_full_transcription_assets(context=context)

    export_mode = "stage3_only"
    exported_pairs: list[dict[str, Any]] = []
    aggregated_json_path: str | None = None
    preview_path: str | None = None

    if _has_complete_stage4_inputs(context):
        raw_pairs = read_json(context.matched_pairs_path)
        if not isinstance(raw_pairs, list):
            raise RuntimeError("matched_pairs.json does not contain a valid list payload.")

        document_cache: dict[str, object] = {}
        copied_images: dict[str, str] = {}
        for raw_pair in sorted(raw_pairs, key=_pair_sort_key):
            if not isinstance(raw_pair, dict):
                continue
            exported_pairs.append(
                _build_export_pair(
                    raw_pair=raw_pair,
                    context=context,
                    document_cache=document_cache,
                    copied_images=copied_images,
                )
            )

        payload = build_export_payload(book_name=context.book_name, pairs=exported_pairs)
        preview_text = render_preview(book_name=context.book_name, pairs=exported_pairs)

        atomic_write_json(context.aggregated_json_path, payload)
        atomic_write_text(context.preview_path, preview_text)
        aggregated_json_path = str(context.aggregated_json_path)
        preview_path = str(context.preview_path)
        export_mode = "full"

    summary = {
        "status": "completed",
        "export_mode": export_mode,
        "output_dir": str(context.result_dir),
        "record_path": str(context.record_path),
        "aggregated_json_path": aggregated_json_path,
        "preview_path": preview_path,
        "full_transcription_dir": str(context.full_transcription_dir),
        "full_transcription_item_count": len(copied_transcription_items),
        "full_transcription_items": copied_transcription_items,
        "pair_count": len(exported_pairs),
    }
    atomic_write_json(
        context.record_path,
        {
            "status": "completed",
            "started_at": started_at,
            "finished_at": _utc_now_iso(),
            "warning_count": 0,
            "summary": summary,
        },
    )
    return summary


def _build_context(output_dir: Path) -> Stage5Context:
    if not output_dir.exists():
        raise FileNotFoundError(f"stage5 output_dir does not exist: {output_dir}")

    match_dir = output_dir.parent / "05_match"
    source_snapshot_dir = match_dir / "source_snapshot"

    return Stage5Context(
        output_dir=output_dir,
        book_root=output_dir.parent,
        match_dir=match_dir,
        source_snapshot_dir=source_snapshot_dir,
        result_dir=output_dir.parent.parent.parent / "result" / output_dir.parent.name,
    )


def _pair_sort_key(raw_pair: object) -> tuple[int, str]:
    if not isinstance(raw_pair, dict):
        return (0, "")
    return (
        int(raw_pair.get("order_index", 0) or 0),
        str(raw_pair.get("pair_id", "")),
    )


def _build_export_pair(
    *,
    raw_pair: dict[str, Any],
    context: Stage5Context,
    document_cache: dict[str, object],
    copied_images: dict[str, str],
) -> dict[str, Any]:
    question_payload = dict(raw_pair.get("question") or {})
    answer_payload = dict(raw_pair.get("answer") or {})
    question_range = SourceRange.from_payload(question_payload.get("source_range"))
    answer_range = SourceRange.from_payload(answer_payload.get("source_range"))

    question_doc = _load_snapshot_document(
        context=context,
        document_cache=document_cache,
        source_relpath=question_range.source_relpath,
    )
    answer_doc = _load_snapshot_document(
        context=context,
        document_cache=document_cache,
        source_relpath=answer_range.source_relpath,
    )

    question_markdown, question_inline_paths = _extract_clean_markdown_block(
        document=question_doc,
        source_range=question_range,
        context=context,
        copied_images=copied_images,
    )
    answer_markdown, answer_inline_paths = _extract_clean_markdown_block(
        document=answer_doc,
        source_range=answer_range,
        context=context,
        copied_images=copied_images,
    )

    question_figure_relpaths = _merge_figure_relpaths(
        inline_paths=question_inline_paths,
        selected_paths=question_payload.get("figure_relpaths", []),
        context=context,
        copied_images=copied_images,
    )
    answer_figure_relpaths = _merge_figure_relpaths(
        inline_paths=answer_inline_paths,
        selected_paths=answer_payload.get("figure_relpaths", []),
        context=context,
        copied_images=copied_images,
    )

    question_markdown = _append_missing_figure_lines(
        markdown=question_markdown,
        figure_relpaths=question_figure_relpaths,
        alt_prefix="question-image",
    )
    answer_markdown = _append_missing_figure_lines(
        markdown=answer_markdown,
        figure_relpaths=answer_figure_relpaths,
        alt_prefix=(str(answer_payload.get("raw_label", "")).strip() or "answer-image"),
    )

    return {
        "pair_id": str(raw_pair.get("pair_id", "")),
        "order_index": int(raw_pair.get("order_index", 0) or 0),
        "catalog_path": [str(item) for item in question_payload.get("catalog_path", [])],
        "catalog_path_text": str(question_payload.get("catalog_path_text", "")),
        "question": {
            "markdown": question_markdown,
            "source_range": question_range,
            "figure_relpaths": question_figure_relpaths,
        },
        "answer": {
            "raw_label": str(answer_payload.get("raw_label", "")),
            "markdown": answer_markdown,
            "source_range": answer_range,
            "figure_relpaths": answer_figure_relpaths,
        },
    }


def _load_snapshot_document(
    *,
    context: Stage5Context,
    document_cache: dict[str, object],
    source_relpath: str,
):
    normalized_source_relpath = str(source_relpath or "").replace("\\", "/").strip()
    if not normalized_source_relpath:
        raise RuntimeError("source_range.source_relpath is required for stage5 export.")
    if normalized_source_relpath in document_cache:
        return document_cache[normalized_source_relpath]

    snapshot_path = context.source_snapshot_dir / Path(normalized_source_relpath).name
    if not snapshot_path.exists():
        raise FileNotFoundError(f"Missing source snapshot for {normalized_source_relpath}: {snapshot_path}")

    document = parse_markdown_document(snapshot_path, source_relpath=normalized_source_relpath)
    document_cache[normalized_source_relpath] = document
    return document


def _extract_clean_markdown_block(
    *,
    document,
    source_range: SourceRange,
    context: Stage5Context,
    copied_images: dict[str, str],
) -> tuple[str, list[str]]:
    start_line = document.clamp_line(source_range.start_line)
    end_line = document.clamp_line(source_range.end_line)
    rendered_lines: list[str] = []
    inline_paths: list[str] = []

    for line in document.lines[start_line - 1 : end_line]:
        if line.comment_payload is not None:
            continue

        def _replace(match: re.Match[str]) -> str:
            copied_relpath = _copy_image_to_result(
                context=context,
                copied_images=copied_images,
                raw_relpath=match.group(2),
            )
            if copied_relpath not in inline_paths:
                inline_paths.append(copied_relpath)
            return f"![{match.group(1)}]({copied_relpath})"

        rendered_lines.append(IMAGE_RE.sub(_replace, line.text))

    return _trim_blank_edges(rendered_lines), inline_paths


def _merge_figure_relpaths(
    *,
    inline_paths: list[str],
    selected_paths: object,
    context: Stage5Context,
    copied_images: dict[str, str],
) -> list[str]:
    merged: list[str] = []
    seen: set[str] = set()

    for relpath in inline_paths:
        if relpath not in seen:
            seen.add(relpath)
            merged.append(relpath)

    for raw_path in selected_paths if isinstance(selected_paths, list) else []:
        rewritten = _copy_image_to_result(
            context=context,
            copied_images=copied_images,
            raw_relpath=str(raw_path),
        )
        if rewritten not in seen:
            seen.add(rewritten)
            merged.append(rewritten)

    return merged


def _append_missing_figure_lines(*, markdown: str, figure_relpaths: list[str], alt_prefix: str) -> str:
    existing_paths = {match.group(2).strip() for match in IMAGE_RE.finditer(markdown)}
    missing_paths = [relpath for relpath in figure_relpaths if relpath not in existing_paths]
    if not missing_paths:
        return markdown

    lines = [markdown.rstrip()] if markdown.strip() else []
    for index, relpath in enumerate(missing_paths, start=1):
        if lines:
            lines.append("")
        lines.append(f"![{alt_prefix}-{index}]({relpath})")
    return "\n".join(lines).strip()


def _copy_image_to_result(
    *,
    context: Stage5Context,
    copied_images: dict[str, str],
    raw_relpath: str,
) -> str:
    canonical_relpath = _canonical_image_relpath(raw_relpath)
    cached = copied_images.get(canonical_relpath)
    if cached is not None:
        return cached

    source_path = context.book_root / Path(canonical_relpath)
    if not source_path.exists():
        raise FileNotFoundError(f"Missing image asset referenced by stage5 export: {source_path}")

    relative_under_figures = canonical_relpath[len("03_transcription/figures/") :]
    destination_relpath = Path("images") / Path(relative_under_figures)
    destination_path = context.result_dir / destination_relpath
    destination_path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source_path, destination_path)

    rewritten = destination_relpath.as_posix()
    copied_images[canonical_relpath] = rewritten
    return rewritten


def _canonical_image_relpath(raw_relpath: str) -> str:
    normalized = str(raw_relpath or "").replace("\\", "/").strip()
    if not normalized:
        raise RuntimeError("Encountered an empty image path while exporting stage5 results.")
    while normalized.startswith("../"):
        normalized = normalized[3:]
    if not normalized.startswith("03_transcription/"):
        normalized = f"03_transcription/{normalized}"
    if not normalized.startswith("03_transcription/figures/"):
        raise RuntimeError(f"Unsupported stage5 image path outside 03_transcription/figures: {raw_relpath}")
    return normalized


def _has_complete_stage4_inputs(context: Stage5Context) -> bool:
    return (
        context.match_dir.exists()
        and context.matched_pairs_path.exists()
        and context.source_snapshot_dir.exists()
        and context.source_snapshot_manifest_path.exists()
    )


def _copy_full_transcription_assets(*, context: Stage5Context) -> list[str]:
    copied_relpaths: list[str] = []
    destination_root = context.full_transcription_dir
    destination_root.mkdir(parents=True, exist_ok=True)

    copied_sources: set[Path] = set()
    for pattern in ("*_习题_完整转录.md", "*_答案_完整转录.md", "*_目录文档骨架.md"):
        for source_path in sorted(context.output_dir.glob(pattern)):
            if not source_path.is_file() or source_path in copied_sources:
                continue
            copied_sources.add(source_path)
            destination_path = destination_root / source_path.name
            shutil.copy2(source_path, destination_path)
            copied_relpaths.append(destination_path.relative_to(context.result_dir).as_posix())

    figures_source_dir = context.output_dir / "figures"
    if figures_source_dir.exists():
        destination_figures_dir = destination_root / "figures"
        shutil.copytree(figures_source_dir, destination_figures_dir, dirs_exist_ok=True)
        copied_relpaths.append(destination_figures_dir.relative_to(context.result_dir).as_posix())

    return copied_relpaths


def _trim_blank_edges(lines: list[str]) -> str:
    start = 0
    end = len(lines)
    while start < end and not lines[start].strip():
        start += 1
    while end > start and not lines[end - 1].strip():
        end -= 1
    return "\n".join(lines[start:end]).strip()


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()
