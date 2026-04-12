from __future__ import annotations

from pathlib import Path
from typing import Any, Iterable

from GPT.client import ResponsesClient, StructuredModelClient
from common.settings import load_settings
from stage0.service import process_source_root as run_stage0_source_root
from stage1.json_io import read_json
from stage1.service import process_source_root as run_stage1_source_root
from stage2.service import process_book_root as run_stage2_book_root
from stage3.service import process_explicit_inputs as run_stage3_explicit_inputs
from stage4.service import run_stage4 as run_stage4_match
from stage5.service import run_stage5

QUESTION_DIR_SUFFIX = "\u4e60\u9898"
ANSWER_DIR_SUFFIX = "\u7b54\u6848"
SKELETON_MARKDOWN_SUFFIX = "\u4e60\u9898_\u76ee\u5f55\u6587\u6863\u9aa8\u67b6.md"


def run_pipeline(
    *,
    source_root: Path = Path("source_file"),
    workspace_root: Path = Path("workspace"),
    provider_profile: str | None = None,
    model: str = "gpt-5.4",
    reasoning_effort: str = "high",
    dpi: int = 200,
    max_page_long_edge_px: int | None = 2600,
    prefix_limit: int = 12,
    suffix_limit: int = 12,
    workers: int = 2,
    move_catalogue_pages: bool = True,
    strip_pages: bool = True,
    resume: bool = True,
    include_stage0: bool = True,
    book_names: Iterable[str] | None = None,
    max_question_pages: int | None = None,
    max_answer_pages: int | None = None,
    answer_two_pass_mode: bool = True,
) -> dict[str, Any]:
    source_root = source_root.resolve()
    workspace_root = workspace_root.resolve()
    selected_books = _normalize_book_names(book_names)

    stage0_summary: dict[str, Any] | None = None
    if include_stage0:
        stage0_summary = run_stage0_source_root(
            source_root,
            workspace_root=workspace_root,
            provider_profile=provider_profile,
            model_client_factory=_build_model_client_factory(
                provider_profile=provider_profile,
                model=model,
                reasoning_effort=reasoning_effort,
            ),
        )

    stage1_summary = run_stage1_source_root(
        source_root,
        workspace_root=workspace_root,
        provider_profile=provider_profile,
        model=model,
        dpi=dpi,
        max_page_long_edge_px=max_page_long_edge_px,
        prefix_limit=prefix_limit,
        suffix_limit=suffix_limit,
        reasoning_effort=reasoning_effort,
        workers=workers,
        move_catalogue_pages=move_catalogue_pages,
        strip_pages=strip_pages,
        resume=resume,
    )

    manifest_paths = [Path(str(path)).resolve() for path in stage1_summary.get("manifest_paths", [])]
    book_results: list[dict[str, Any]] = []
    seen_selected_books: set[str] = set()
    stage4_completed_book_count = 0
    stage5_completed_book_count = 0

    for manifest_path in manifest_paths:
        manifest = read_json(manifest_path)
        book_name = _resolve_book_name(manifest, manifest_path)
        if selected_books and book_name not in selected_books:
            continue
        seen_selected_books.add(book_name)

        book_root = manifest_path.parent.parent
        question_dir = _resolve_doc_dir(
            book_root=book_root,
            book_name=book_name,
            stage1_manifest=manifest,
            doc_kind="question",
            fallback_suffix=QUESTION_DIR_SUFFIX,
        )
        answer_dir = _resolve_doc_dir(
            book_root=book_root,
            book_name=book_name,
            stage1_manifest=manifest,
            doc_kind="answer",
            fallback_suffix=ANSWER_DIR_SUFFIX,
        )

        book_result: dict[str, Any] = {
            "book_name": book_name,
            "book_root": str(book_root),
            "stage1_manifest_path": str(manifest_path),
            "question_dir": str(question_dir) if question_dir is not None else None,
            "answer_dir": str(answer_dir) if answer_dir is not None else None,
        }

        if question_dir is None:
            book_result["status"] = "skipped"
            book_result["skip_reason"] = "stage2 requires a question page directory from stage1."
            book_results.append(book_result)
            continue

        stage2_summary = run_stage2_book_root(
            book_root,
            provider_profile=provider_profile,
            model=model,
            reasoning_effort=reasoning_effort,
            resume=resume,
        )
        book_result["stage2"] = stage2_summary

        skeleton_md = _resolve_skeleton_path(
            book_root=book_root,
            book_name=book_name,
            stage2_summary=stage2_summary,
        )
        book_result["skeleton_markdown_path"] = str(skeleton_md)

        if answer_dir is None:
            book_result["status"] = "completed_with_warning"
            book_result["stop_stage"] = "stage2"
            book_result["stop_reason"] = "stage3 requires an answer page directory from stage1."
            book_results.append(book_result)
            continue

        stage3_summary = run_stage3_explicit_inputs(
            book_name=book_name,
            question_dir=question_dir,
            answer_dir=answer_dir,
            skeleton_md=skeleton_md,
            output_root=workspace_root,
            provider_profile=provider_profile,
            model=model,
            reasoning_effort=reasoning_effort,
            resume=resume,
            max_question_pages=max_question_pages,
            max_answer_pages=max_answer_pages,
            answer_two_pass_mode=answer_two_pass_mode,
            mode="all",
        )
        book_result["stage3"] = stage3_summary

        stage4_summary = run_stage4_match(
            output_dir=Path(str(stage3_summary["output_dir"])).resolve(),
            provider_profile=provider_profile,
            model=model,
            reasoning_effort=reasoning_effort,
            resume=resume,
        )
        book_result["stage4"] = stage4_summary
        stage5_summary = run_stage5(output_dir=Path(str(stage3_summary["output_dir"])).resolve())
        book_result["stage5"] = stage5_summary
        book_result["status"] = _combine_statuses(
            [
                stage2_summary.get("status"),
                stage3_summary.get("status"),
                stage4_summary.get("status"),
                stage5_summary.get("status"),
            ]
        )
        if str(stage4_summary.get("status", "")).strip().lower() == "completed":
            stage4_completed_book_count += 1
        if str(stage5_summary.get("status", "")).strip().lower() == "completed":
            stage5_completed_book_count += 1
        book_results.append(book_result)

    missing_selected_books = sorted(selected_books - seen_selected_books) if selected_books else []
    if missing_selected_books:
        for book_name in missing_selected_books:
            book_results.append(
                {
                    "book_name": book_name,
                    "status": "skipped",
                    "skip_reason": "Book was not discovered by stage1 under the current source root.",
                }
            )

    overall_status = _combine_statuses(
        [result.get("status") for result in book_results],
        treat_empty_as_warning=True,
    )

    return {
        "status": overall_status,
        "source_root": str(source_root),
        "workspace_root": str(workspace_root),
        "selected_books": sorted(selected_books),
        "missing_selected_books": missing_selected_books,
        "stage0": stage0_summary,
        "stage1": stage1_summary,
        "discovered_book_count": int(stage1_summary.get("book_count", len(manifest_paths)) or 0),
        "processed_book_count": len(book_results),
        "stage4_completed_book_count": stage4_completed_book_count,
        "stage5_completed_book_count": stage5_completed_book_count,
        "book_results": book_results,
    }


def _build_model_client_factory(
    *,
    provider_profile: str | None,
    model: str,
    reasoning_effort: str,
):
    def factory() -> StructuredModelClient:
        settings = load_settings(profile_name=provider_profile)
        settings.model = model
        settings.reasoning_effort = reasoning_effort
        return ResponsesClient(settings)

    return factory


def _normalize_book_names(book_names: Iterable[str] | None) -> set[str]:
    if book_names is None:
        return set()
    normalized = {
        str(book_name).strip()
        for book_name in book_names
        if str(book_name).strip()
    }
    return normalized


def _resolve_book_name(stage1_manifest: dict[str, Any], manifest_path: Path) -> str:
    book_name = str(stage1_manifest.get("book_name", "")).strip()
    return book_name or manifest_path.parent.parent.name


def _resolve_doc_dir(
    *,
    book_root: Path,
    book_name: str,
    stage1_manifest: dict[str, Any],
    doc_kind: str,
    fallback_suffix: str,
) -> Path | None:
    docs = stage1_manifest.get("docs", [])
    if isinstance(docs, list):
        for item in docs:
            if not isinstance(item, dict):
                continue
            if str(item.get("doc_kind", "")).strip().lower() != doc_kind:
                continue
            doc_dir_raw = str(item.get("doc_dir", "")).strip()
            if doc_dir_raw:
                doc_dir = Path(doc_dir_raw).resolve()
                if doc_dir.exists():
                    return doc_dir
            break

    fallback = book_root / "00_cut_raw_image" / f"{book_name}_{fallback_suffix}"
    return fallback if fallback.exists() else None


def _resolve_skeleton_path(
    *,
    book_root: Path,
    book_name: str,
    stage2_summary: dict[str, Any],
) -> Path:
    summary_path = str(stage2_summary.get("skeleton_markdown_path", "")).strip()
    if summary_path:
        skeleton_md = Path(summary_path).resolve()
        if skeleton_md.exists():
            return skeleton_md

    fallback = book_root / "02_dictionary" / f"{book_name}_{SKELETON_MARKDOWN_SUFFIX}"
    if fallback.exists():
        return fallback.resolve()
    raise FileNotFoundError(f"Missing stage2 skeleton markdown for {book_name}: {fallback}")


def _combine_statuses(
    statuses: Iterable[object],
    *,
    treat_empty_as_warning: bool = False,
) -> str:
    normalized = [str(status or "").strip().lower() for status in statuses if str(status or "").strip()]
    if any(status == "failed" for status in normalized):
        return "failed"
    if not normalized:
        return "completed_with_warning" if treat_empty_as_warning else "completed"
    if any(status not in {"completed"} for status in normalized):
        return "completed_with_warning"
    return "completed"
