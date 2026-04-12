from __future__ import annotations

from pathlib import Path

from common.page_naming import page_sort_key

from stage3.context_memory import infer_book_summary
from stage3.models import Stage3Context, Stage3RunRecord
from stage3.record import utc_now_iso, write_record


def bootstrap_run(
    *,
    book_name: str,
    question_dir: Path,
    answer_dir: Path,
    skeleton_md: Path,
    output_root: Path,
    provider_profile: str | None,
    max_question_pages: int | None,
    max_answer_pages: int | None,
    run_signature: dict[str, object],
    record_path: Path | None = None,
) -> tuple[Stage3Context, Stage3RunRecord]:
    question_dir = question_dir.resolve()
    answer_dir = answer_dir.resolve()
    skeleton_md = skeleton_md.resolve()
    output_root = output_root.resolve()

    if not question_dir.is_dir():
        raise FileNotFoundError(f"Question page directory not found: {question_dir}")
    if not answer_dir.is_dir():
        raise FileNotFoundError(f"Answer page directory not found: {answer_dir}")
    if not skeleton_md.is_file():
        raise FileNotFoundError(f"Skeleton markdown not found: {skeleton_md}")

    question_pages = sorted(question_dir.glob("page_*.png"), key=page_sort_key)
    answer_pages = sorted(answer_dir.glob("page_*.png"), key=page_sort_key)
    if not question_pages:
        raise FileNotFoundError(f"No question page images were found in {question_dir}")
    answer_warning = ""
    if not answer_pages:
        answer_warning = (
            f"No answer page images were found in {answer_dir}. "
            "Continuing with empty answer transcription."
        )

    if max_question_pages is not None:
        question_pages = question_pages[:max_question_pages]
    if max_answer_pages is not None:
        answer_pages = answer_pages[:max_answer_pages]
    if not question_pages:
        raise ValueError("Question page limit filtered out every page.")
    if not answer_pages and not answer_warning:
        raise ValueError("Answer page limit filtered out every page.")

    output_book_root = output_root / book_name
    output_dir = output_book_root / "03_transcription"
    output_dir.mkdir(parents=True, exist_ok=True)

    context = Stage3Context(
        book_name=book_name,
        question_dir=question_dir,
        answer_dir=answer_dir,
        skeleton_md=skeleton_md,
        output_root=output_root,
        output_book_root=output_book_root,
        output_dir=output_dir,
        record_path=output_dir / "stage3_record.json",
        provider_profile=provider_profile,
        question_pages=question_pages,
        answer_pages=answer_pages,
        book_summary=infer_book_summary(
            book_name=book_name,
            question_page_count=len(question_pages),
            answer_page_count=len(answer_pages),
        ),
        max_question_pages=max_question_pages,
        max_answer_pages=max_answer_pages,
        run_signature=dict(run_signature),
    )
    resolved_record_path = record_path.resolve() if record_path is not None else context.record_path
    record = Stage3RunRecord(
        book_name=book_name,
        question_dir=question_dir,
        answer_dir=answer_dir,
        skeleton_md=skeleton_md,
        output_root=output_root,
        output_book_root=output_book_root,
        output_dir=output_dir,
        record_path=resolved_record_path,
        provider_profile=provider_profile,
        run_signature=dict(run_signature),
        started_at=utc_now_iso(),
    )
    if answer_warning:
        record.warnings.append(answer_warning)
    write_record(record)
    return context, record
