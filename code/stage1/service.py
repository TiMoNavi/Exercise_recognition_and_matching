from __future__ import annotations

import shutil
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable

from GPT.client import ResponsesClient, StructuredModelClient
from common.page_naming import build_page_filename
from common.settings import load_settings
from stage1.catalogue import split_catalogue_pages
from stage1.discovery import derive_book_name, discover_books
from stage1.json_io import write_json
from stage1.models import ArchiveResult, BookInput, DocInput, DocKind, DocProcessResult
from stage1.page_no_offset import PAGE_NO_OFFSET_FILENAME, apply_page_no_offset, calculate_page_no_offset
from stage1.record import (
    build_stage1_record,
    complete_doc,
    finish_book_subphase,
    finish_doc_subphase,
    mark_stage1_completed,
    mark_stage1_failed,
    start_book_subphase,
    start_doc_subphase,
    write_stage1_record,
)
from stage1.render import (
    DEFAULT_MAX_PAGE_LONG_EDGE_PX,
    PAGES_MANIFEST_NAME,
    remove_pages_from_manifest,
    render_pdf,
)
from stage1.scan import (
    PREFIX_SCAN_FILENAME,
    SUFFIX_SCAN_FILENAME,
    scan_prefix_pages,
    scan_suffix_pages,
)


def process_source_root(
    source_root: Path,
    *,
    workspace_root: Path = Path("workspace"),
    provider_profile: str | None = None,
    model: str = "gpt-5.4",
    dpi: int = 200,
    max_page_long_edge_px: int | None = DEFAULT_MAX_PAGE_LONG_EDGE_PX,
    prefix_limit: int = 12,
    suffix_limit: int = 12,
    reasoning_effort: str = "high",
    workers: int = 2,
    move_catalogue_pages: bool = True,
    strip_pages: bool = True,
    resume: bool = True,
    model_client_factory: Callable[[], StructuredModelClient] | None = None,
) -> dict[str, object]:
    source_root = source_root.resolve()
    workspace_root = workspace_root.resolve()
    normalized_max_page_long_edge_px = _normalize_max_page_long_edge_px(max_page_long_edge_px)
    books = discover_books(source_root)

    if model_client_factory is None:
        model_client_factory = _build_model_client_factory(
            provider_profile=provider_profile,
            model=model,
            reasoning_effort=reasoning_effort,
        )

    if workers <= 1 or len(books) <= 1:
        results = [
            process_book_input(
                book,
                workspace_root=workspace_root,
                dpi=dpi,
                max_page_long_edge_px=normalized_max_page_long_edge_px,
                prefix_limit=prefix_limit,
                suffix_limit=suffix_limit,
                reasoning_effort=reasoning_effort,
                move_catalogue_pages=move_catalogue_pages,
                strip_pages=strip_pages,
                resume=resume,
                model_client_factory=model_client_factory,
            )
            for book in books
        ]
    else:
        with ThreadPoolExecutor(max_workers=max(1, workers)) as executor:
            futures = [
                executor.submit(
                    process_book_input,
                    book,
                    workspace_root=workspace_root,
                    dpi=dpi,
                    max_page_long_edge_px=normalized_max_page_long_edge_px,
                    prefix_limit=prefix_limit,
                    suffix_limit=suffix_limit,
                    reasoning_effort=reasoning_effort,
                    move_catalogue_pages=move_catalogue_pages,
                    strip_pages=strip_pages,
                    resume=resume,
                    model_client_factory=model_client_factory,
                )
                for book in books
            ]
            results = [future.result() for future in futures]

    manifest_paths = sorted(str(result["manifest_path"]) for result in results)
    record_paths = sorted(str(result["record_path"]) for result in results)
    return {
        "source_root": str(source_root),
        "workspace_root": str(workspace_root),
        "book_count": len(books),
        "manifest_paths": manifest_paths,
        "record_paths": record_paths,
    }


def process_book(
    *,
    book_name: str | None = None,
    source_dir: Path | None = None,
    question_pdf: Path | None = None,
    answer_pdf: Path | None = None,
    warnings: list[str] | None = None,
    workspace_root: Path = Path("workspace"),
    provider_profile: str | None = None,
    model: str = "gpt-5.4",
    dpi: int = 200,
    max_page_long_edge_px: int | None = DEFAULT_MAX_PAGE_LONG_EDGE_PX,
    prefix_limit: int = 12,
    suffix_limit: int = 12,
    reasoning_effort: str = "high",
    move_catalogue_pages: bool = True,
    strip_pages: bool = True,
    resume: bool = True,
    model_client_factory: Callable[[], StructuredModelClient] | None = None,
) -> dict[str, object]:
    book = _resolve_book_input(
        book_name=book_name,
        source_dir=source_dir,
        question_pdf=question_pdf,
        answer_pdf=answer_pdf,
        warnings=warnings or [],
    )
    if model_client_factory is None:
        model_client_factory = _build_model_client_factory(
            provider_profile=provider_profile,
            model=model,
            reasoning_effort=reasoning_effort,
        )
    return process_book_input(
        book,
        workspace_root=workspace_root.resolve(),
        dpi=dpi,
        max_page_long_edge_px=_normalize_max_page_long_edge_px(max_page_long_edge_px),
        prefix_limit=prefix_limit,
        suffix_limit=suffix_limit,
        reasoning_effort=reasoning_effort,
        move_catalogue_pages=move_catalogue_pages,
        strip_pages=strip_pages,
        resume=resume,
        model_client_factory=model_client_factory,
    )


def process_book_input(
    book: BookInput,
    *,
    workspace_root: Path,
    dpi: int,
    max_page_long_edge_px: int | None,
    prefix_limit: int,
    suffix_limit: int,
    reasoning_effort: str,
    move_catalogue_pages: bool,
    strip_pages: bool,
    resume: bool,
    model_client_factory: Callable[[], StructuredModelClient],
) -> dict[str, object]:
    workspace_root = workspace_root.resolve()
    book_root = workspace_root / book.book_name
    raw_root = book_root / "00_cut_raw_image"
    manifest_root = book_root / "01_manifest"
    raw_root.mkdir(parents=True, exist_ok=True)
    manifest_root.mkdir(parents=True, exist_ok=True)
    render_config = {
        "dpi": int(dpi),
        "image_format": "png",
        "max_page_long_edge_px": max_page_long_edge_px,
        "long_edge_policy": "cap_only",
    }

    warnings = list(book.warnings)
    if book.question_pdf is None:
        warnings.append("Missing question PDF.")
    if book.answer_pdf is None:
        warnings.append("Missing answer PDF.")

    stage1_record_path = manifest_root / "stage1_record.json"
    stage1_record = build_stage1_record(
        book=book,
        book_root=book_root,
        raw_root=raw_root,
        manifest_root=manifest_root,
        warnings=warnings,
    )
    write_stage1_record(stage1_record_path, stage1_record)

    model_client = model_client_factory()
    try:
        docs: list[DocProcessResult] = []
        for doc in book.iter_docs():
            docs.append(
                _process_single_doc(
                    doc,
                    raw_root=raw_root,
                    model_client=model_client,
                    dpi=dpi,
                    max_page_long_edge_px=max_page_long_edge_px,
                    prefix_limit=prefix_limit,
                    suffix_limit=suffix_limit,
                    reasoning_effort=reasoning_effort,
                    resume=resume,
                    progress_callback=lambda doc_kind, subphase, details=None: _update_doc_runtime(
                        stage1_record,
                        stage1_record_path,
                        doc_kind=doc_kind,
                        subphase=subphase,
                        details=details,
                    ),
                )
            )
            complete_doc(stage1_record, stage1_record_path, doc_result=docs[-1])

        docs_by_kind = {doc.doc_kind: doc for doc in docs}
        question_result = docs_by_kind.get(DocKind.QUESTION)

        start_book_subphase(
            stage1_record,
            stage1_record_path,
            subphase="catalogue",
            doc_kind=DocKind.QUESTION if question_result is not None else None,
        )
        catalogue_dir = raw_root / f"{book.book_name}_目录"
        catalogue_result = split_catalogue_pages(
            book_name=book.book_name,
            question_doc_dir=question_result.doc_dir if question_result is not None else None,
            question_prefix_records=question_result.prefix_records if question_result is not None else None,
            catalogue_dir=catalogue_dir,
            move_pages=move_catalogue_pages,
        )
        if question_result is not None:
            question_result.catalogue_split_path = catalogue_result.catalogue_manifest_path
            question_result.catalogue_page_count = catalogue_result.catalogue_page_count
            if move_catalogue_pages and catalogue_result.moved_page_nos:
                remove_pages_from_manifest(question_result.doc_dir, set(catalogue_result.moved_page_nos))
        finish_book_subphase(
            stage1_record,
            stage1_record_path,
            subphase="catalogue",
            doc_kind=DocKind.QUESTION if question_result is not None else None,
            details={"catalogue_page_count": catalogue_result.catalogue_page_count},
        )

        for doc_result in docs:
            start_book_subphase(stage1_record, stage1_record_path, subphase="archive", doc_kind=doc_result.doc_kind)
            archive_result = _archive_pages(
                book_name=book.book_name,
                doc_result=doc_result,
                raw_root=raw_root,
                strip_pages=strip_pages,
            )
            doc_result.irrelevant_pages_path = archive_result.archive_manifest_path
            doc_result.irrelevant_page_count = archive_result.archived_page_count
            finish_book_subphase(
                stage1_record,
                stage1_record_path,
                subphase="archive",
                doc_kind=doc_result.doc_kind,
                details={"irrelevant_page_count": archive_result.archived_page_count},
            )
            complete_doc(stage1_record, stage1_record_path, doc_result=doc_result)

        stage1_manifest_path = manifest_root / "stage1_manifest.json"
        stage1_summary_path = manifest_root / "stage1_summary.json"
        status = "completed_with_warning" if warnings else "completed"
        start_book_subphase(stage1_record, stage1_record_path, subphase="finalize")
        manifest_payload = {
            "book_name": book.book_name,
            "workspace_root": book_root,
            "question_pdf": book.question_pdf,
            "answer_pdf": book.answer_pdf,
            "status": status,
            "warnings": warnings,
            "render_config": dict(render_config),
            "docs": [_doc_manifest_payload(doc) for doc in docs],
        }
        summary_payload = {
            "book_name": book.book_name,
            "status": status,
            "doc_count": len(docs),
            "warning_count": len(warnings),
            "question_pdf": book.question_pdf,
            "answer_pdf": book.answer_pdf,
            "render_config": dict(render_config),
        }
        write_json(stage1_manifest_path, manifest_payload)
        write_json(stage1_summary_path, summary_payload)
        mark_stage1_completed(
            stage1_record,
            stage1_record_path,
            status=status,
            manifest_path=stage1_manifest_path,
            summary_path=stage1_summary_path,
        )
        return {
            "book_name": book.book_name,
            "book_root": book_root,
            "status": status,
            "manifest_path": stage1_manifest_path,
            "summary_path": stage1_summary_path,
            "record_path": stage1_record_path,
        }
    except Exception as exc:
        mark_stage1_failed(stage1_record, stage1_record_path, exc)
        raise
    finally:
        if hasattr(model_client, "close"):
            model_client.close()


def _build_model_client_factory(
    *,
    provider_profile: str | None,
    model: str,
    reasoning_effort: str,
) -> Callable[[], StructuredModelClient]:
    def factory() -> StructuredModelClient:
        settings = load_settings(profile_name=provider_profile)
        settings.model = model
        settings.reasoning_effort = reasoning_effort
        return ResponsesClient(settings)

    return factory


def _resolve_book_input(
    *,
    book_name: str | None,
    source_dir: Path | None,
    question_pdf: Path | None,
    answer_pdf: Path | None,
    warnings: list[str],
) -> BookInput:
    if source_dir is not None and (question_pdf is not None or answer_pdf is not None):
        raise ValueError("source_dir cannot be combined with question_pdf/answer_pdf.")

    if source_dir is not None:
        candidates = discover_books(source_dir.resolve())
        normalized_book_name = str(book_name or "").strip()
        if normalized_book_name:
            candidates = [item for item in candidates if item.book_name == normalized_book_name]
        if not candidates:
            raise FileNotFoundError(f"No stage1 book input discovered under {source_dir}.")
        if len(candidates) != 1:
            raise ValueError(f"Expected exactly one book under {source_dir}, found {len(candidates)}.")
        candidate = candidates[0]
        return BookInput(
            book_name=candidate.book_name,
            question_pdf=candidate.question_pdf,
            answer_pdf=candidate.answer_pdf,
            warnings=[*warnings, *candidate.warnings],
        )

    resolved_question = question_pdf.resolve() if question_pdf is not None else None
    resolved_answer = answer_pdf.resolve() if answer_pdf is not None else None
    if resolved_question is None and resolved_answer is None:
        raise ValueError("At least one of source_dir, question_pdf, or answer_pdf is required.")

    normalized_book_name = str(book_name or "").strip()
    if not normalized_book_name:
        seed_path = resolved_question or resolved_answer
        assert seed_path is not None
        normalized_book_name = derive_book_name(seed_path.stem)
    if not normalized_book_name:
        raise ValueError("book_name could not be resolved.")

    derived_warnings = list(warnings)
    if resolved_question is not None and resolved_answer is not None:
        question_name = derive_book_name(resolved_question.stem)
        answer_name = derive_book_name(resolved_answer.stem)
        if question_name and answer_name and question_name != answer_name and not book_name:
            derived_warnings.append(
                f"Question/answer filenames imply different book names: {question_name} vs {answer_name}. "
                f"Using {normalized_book_name}."
            )
    return BookInput(
        book_name=normalized_book_name,
        question_pdf=resolved_question,
        answer_pdf=resolved_answer,
        warnings=derived_warnings,
    )


def _process_single_doc(
    doc: DocInput,
    *,
    raw_root: Path,
    model_client: StructuredModelClient,
    dpi: int,
    max_page_long_edge_px: int | None,
    prefix_limit: int,
    suffix_limit: int,
    reasoning_effort: str,
    resume: bool,
    progress_callback: Callable[[DocKind, str, dict[str, object] | None], None] | None = None,
) -> DocProcessResult:
    doc_dir = raw_root / doc.doc_dir_name

    _emit_doc_progress(progress_callback, doc.doc_kind, "render", state="start")
    render_pdf(
        doc.pdf_path,
        doc_dir,
        dpi=dpi,
        max_page_long_edge_px=max_page_long_edge_px,
        resume=resume,
    )
    _emit_doc_progress(
        progress_callback,
        doc.doc_kind,
        "render",
        state="finish",
        details={
            "doc_dir": str(doc_dir),
            "render_dpi": int(dpi),
            "max_page_long_edge_px": max_page_long_edge_px,
        },
    )

    _emit_doc_progress(progress_callback, doc.doc_kind, "prefix_scan", state="start")
    prefix_records = scan_prefix_pages(
        doc_dir,
        doc_kind=doc.doc_kind,
        model_client=model_client,
        prefix_limit=prefix_limit,
        reasoning_effort=reasoning_effort,
        resume=resume,
    )
    _emit_doc_progress(
        progress_callback,
        doc.doc_kind,
        "prefix_scan",
        state="finish",
        details={"prefix_record_count": len(prefix_records)},
    )

    _emit_doc_progress(progress_callback, doc.doc_kind, "renumber", state="start")
    decision = calculate_page_no_offset(prefix_records)
    _, renumbering_status = apply_page_no_offset(doc_dir, decision)
    _emit_doc_progress(
        progress_callback,
        doc.doc_kind,
        "renumber",
        state="finish",
        details={
            "page_no_offset": decision.selected_offset,
            "renumbering_status": renumbering_status,
        },
    )

    if renumbering_status == "renamed":
        _emit_doc_progress(progress_callback, doc.doc_kind, "prefix_scan", state="start")
        prefix_records = scan_prefix_pages(
            doc_dir,
            doc_kind=doc.doc_kind,
            model_client=model_client,
            prefix_limit=prefix_limit,
            reasoning_effort=reasoning_effort,
            resume=False,
        )
        _emit_doc_progress(
            progress_callback,
            doc.doc_kind,
            "prefix_scan",
            state="finish",
            details={"prefix_record_count": len(prefix_records)},
        )

    _emit_doc_progress(progress_callback, doc.doc_kind, "suffix_scan", state="start")
    suffix_records = scan_suffix_pages(
        doc_dir,
        doc_kind=doc.doc_kind,
        model_client=model_client,
        suffix_limit=suffix_limit,
        reasoning_effort=reasoning_effort,
        resume=False if renumbering_status == "renamed" else resume,
    )
    _emit_doc_progress(
        progress_callback,
        doc.doc_kind,
        "suffix_scan",
        state="finish",
        details={"suffix_record_count": len(suffix_records)},
    )

    return DocProcessResult(
        doc_kind=doc.doc_kind,
        pdf_path=doc.pdf_path,
        doc_dir=doc_dir,
        pages_manifest_path=doc_dir / PAGES_MANIFEST_NAME,
        prefix_scan_path=doc_dir / PREFIX_SCAN_FILENAME,
        suffix_scan_path=doc_dir / SUFFIX_SCAN_FILENAME,
        page_no_offset_path=doc_dir / PAGE_NO_OFFSET_FILENAME,
        page_no_offset=decision.selected_offset,
        renumbering_status=renumbering_status,
        filename_page_no_is_corrected=decision.selected_offset is not None,
        render_dpi=int(dpi),
        max_page_long_edge_px=max_page_long_edge_px,
        prefix_records=prefix_records,
        suffix_records=suffix_records,
    )


def _archive_pages(
    *,
    book_name: str,
    doc_result: DocProcessResult,
    raw_root: Path,
    strip_pages: bool,
) -> ArchiveResult:
    archive_dir = raw_root / "_废页" / f"{book_name}_{doc_result.doc_kind.cn_suffix}"
    if archive_dir.exists():
        shutil.rmtree(archive_dir)
    archive_dir.mkdir(parents=True, exist_ok=True)

    is_answer_doc = getattr(doc_result.doc_kind, "value", doc_result.doc_kind) == DocKind.ANSWER.value
    archived_page_nos = sorted(
        {
            record.page_no
            for record in doc_result.prefix_records
            if record.page_role == "irrelevant"
        }
        | {
            record.page_no
            for record in doc_result.prefix_records
            if is_answer_doc and record.page_role == "toc"
        }
        | {
            record.page_no
            for record in doc_result.suffix_records
            if record.page_role == "irrelevant_tail"
        }
    )
    operations: list[dict[str, str]] = []
    for page_no in archived_page_nos:
        source_path = doc_result.doc_dir / build_page_filename(page_no)
        if not source_path.exists():
            continue
        target_path = archive_dir / source_path.name
        if strip_pages:
            source_path.rename(target_path)
            operation_name = "move"
        else:
            shutil.copy2(source_path, target_path)
            operation_name = "copy"
        operations.append(
            {
                "operation": operation_name,
                "source_path": str(source_path),
                "target_path": str(target_path),
            }
        )

    if strip_pages and archived_page_nos:
        remove_pages_from_manifest(doc_result.doc_dir, set(archived_page_nos))

    manifest_path = doc_result.doc_dir / "irrelevant_pages.json"
    write_json(
        manifest_path,
        {
            "archive_dir": archive_dir,
            "archived_page_count": len(operations),
            "strip_pages": strip_pages,
            "operations": operations,
        },
    )
    return ArchiveResult(
        archive_manifest_path=manifest_path,
        archive_dir=archive_dir,
        archived_page_count=len(operations),
        archived_page_nos=archived_page_nos,
    )


def _update_doc_runtime(
    record: dict[str, object],
    record_path: Path,
    *,
    doc_kind: DocKind,
    subphase: str,
    details: dict[str, object] | None = None,
) -> None:
    payload = dict(details or {})
    state = str(payload.pop("state", "start")).strip().lower()
    if state == "finish":
        finish_doc_subphase(record, record_path, doc_kind=doc_kind, subphase=subphase, details=payload)
        return
    start_doc_subphase(record, record_path, doc_kind=doc_kind, subphase=subphase)


def _emit_doc_progress(
    progress_callback: Callable[[DocKind, str, dict[str, object] | None], None] | None,
    doc_kind: DocKind,
    subphase: str,
    *,
    state: str,
    details: dict[str, object] | None = None,
) -> None:
    if progress_callback is None:
        return
    payload = dict(details or {})
    payload["state"] = state
    progress_callback(doc_kind, subphase, payload)


def _doc_manifest_payload(doc: DocProcessResult) -> dict[str, object]:
    return {
        "doc_kind": doc.doc_kind.value,
        "pdf_path": doc.pdf_path,
        "doc_dir": doc.doc_dir,
        "pages_manifest_path": doc.pages_manifest_path,
        "prefix_scan_path": doc.prefix_scan_path,
        "suffix_scan_path": doc.suffix_scan_path,
        "page_no_offset_path": doc.page_no_offset_path,
        "catalogue_split_path": doc.catalogue_split_path,
        "irrelevant_pages_path": doc.irrelevant_pages_path,
        "catalogue_page_count": doc.catalogue_page_count,
        "irrelevant_page_count": doc.irrelevant_page_count,
        "page_no_offset": doc.page_no_offset,
        "renumbering_status": doc.renumbering_status,
        "filename_page_no_is_corrected": doc.filename_page_no_is_corrected,
        "render_config": {
            "dpi": doc.render_dpi,
            "image_format": "png",
            "max_page_long_edge_px": doc.max_page_long_edge_px,
            "long_edge_policy": "cap_only",
        },
        "warnings": doc.warnings,
    }


def _normalize_max_page_long_edge_px(value: int | None) -> int | None:
    if value is None:
        return None
    try:
        normalized = int(value)
    except (TypeError, ValueError):
        return None
    return normalized if normalized > 0 else None
