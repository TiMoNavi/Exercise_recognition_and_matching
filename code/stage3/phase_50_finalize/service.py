from __future__ import annotations

from stage1.json_io import write_json
from stage3.models import AnswerCheckpoint, OutlineSlot, QuestionCheckpoint, Stage3Context, Stage3RunRecord
from stage3.phase_50_finalize.renderers import render_answer_markdown, render_question_markdown
from stage3.record import finish_phase


def run(
    context: Stage3Context,
    record: Stage3RunRecord,
    *,
    document_title: str,
    outline_slots: list[OutlineSlot],
    question_checkpoint: QuestionCheckpoint,
    answer_checkpoint: AnswerCheckpoint,
) -> dict[str, object]:
    phase_name = "phase_50_finalize"
    question_md_path = context.question_markdown_path
    answer_md_path = context.answer_markdown_path
    all_figure_assets = [*question_checkpoint.figure_assets, *answer_checkpoint.figure_assets]
    figure_lookup = {asset.figure_id: asset for asset in all_figure_assets}

    question_md_path.write_text(
        render_question_markdown(
            document_title=document_title,
            outline_slots=outline_slots,
            slot_chunks=question_checkpoint.slot_chunks,
            figure_lookup=figure_lookup,
            placement_lookup=question_checkpoint.placement_decisions,
        ),
        encoding="utf-8",
    )
    answer_md_path.write_text(
        render_answer_markdown(
            document_title=document_title,
            chunks=answer_checkpoint.chunks,
            figure_lookup=figure_lookup,
            placement_lookup=answer_checkpoint.placement_decisions,
        ),
        encoding="utf-8",
    )
    write_json(context.figure_assets_path, all_figure_assets)

    status = "completed_with_warning" if record.warnings else "completed"
    summary = {
        "status": status,
        "book_name": context.book_name,
        "output_dir": str(context.output_dir),
        "record_path": str(context.record_path),
        "question_markdown_path": str(question_md_path),
        "answer_markdown_path": str(answer_md_path),
        "figure_assets_path": str(context.figure_assets_path),
        "question_page_count": len(context.question_pages),
        "answer_page_count": len(context.answer_pages),
        "question_step_count": question_checkpoint.next_page_index,
        "answer_step_count": answer_checkpoint.next_page_index,
        "question_page_limit": context.max_question_pages,
        "answer_page_limit": context.max_answer_pages,
        "warning_count": len(record.warnings),
    }
    finish_phase(
        record,
        phase_name,
        status=status,
        message="finalized stage3 outputs",
        details=summary,
    )
    return summary
