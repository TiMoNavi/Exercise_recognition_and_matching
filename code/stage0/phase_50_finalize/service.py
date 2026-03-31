from __future__ import annotations

from pathlib import Path

from stage0.models import BookGroup, ClassifiedUnit, DocRole, Stage0Context, Stage0RunRecord, Stage0Status
from stage0.phase_30_merge.service import merge_pdfs_to_path
from stage0.phase_50_finalize.routing import ensure_clean_dir, move_artifact, move_to_category, move_to_trash
from stage0.record import finish_phase, start_phase, write_record


def run(
    context: Stage0Context,
    record: Stage0RunRecord,
    classified_units: list[ClassifiedUnit],
    groups: list[BookGroup],
) -> dict[str, object]:
    phase_name = "phase_50_finalize"
    start_phase(record, phase_name, "route outputs and write final record")
    moved_units: set[str] = set()
    protected_paths: set[Path] = set()
    match_fail_dir = context.input_root / "匹配失败文档"
    manual_dir = context.input_root / "待人工确认"

    completed_books = 0
    for group in groups:
        if group.status in {Stage0Status.COMPLETED, Stage0Status.MATCHED, Stage0Status.NEEDS_SPLIT}:
            if _materialize_group(context, group):
                completed_books += 1
                protected_paths.update(_protected_group_paths(group))
                for unit in group.all_units():
                    _consume_source_unit(unit, context, moved_units, protected_paths)
                continue
        target_dir = manual_dir if group.status is Stage0Status.MANUAL_REVIEW else match_fail_dir
        for unit in group.all_units():
            _route_unit(unit, target_dir, moved_units)

    for unit in classified_units:
        if unit.unit_id in moved_units:
            continue
        target_dir = manual_dir if unit.status is Stage0Status.MANUAL_REVIEW else match_fail_dir
        _route_unit(unit, target_dir, moved_units)

    record.units = classified_units
    record.groups = groups
    group_status_counts = _count_group_statuses(groups)
    warning_needed = any(status != Stage0Status.COMPLETED.value for status in group_status_counts)
    summary = {
        "status": "completed_with_warning" if warning_needed else "completed",
        "input_root": str(context.input_root),
        "workspace_root": str(context.workspace_root),
        "record_path": str(context.record_path),
        "completed_books": completed_books,
        "group_count": len(groups),
        "group_status_counts": group_status_counts,
    }
    record.summary = summary
    write_record(record)
    finish_phase(
        record,
        phase_name,
        status="completed",
        message="finalize phase completed",
        details=summary,
    )
    return summary


def _count_group_statuses(groups: list[BookGroup]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for group in groups:
        key = group.status.value
        counts[key] = counts.get(key, 0) + 1
    return counts


def _materialize_group(context: Stage0Context, group: BookGroup) -> bool:
    question_artifact = _prepare_final_side(context, group, DocRole.QUESTION, group.question_outputs)
    answer_artifact = _prepare_final_side(context, group, DocRole.ANSWER, group.answer_outputs)
    if question_artifact is None or answer_artifact is None:
        return False

    output_dir = context.input_root / group.canonical_name
    ensure_clean_dir(output_dir, context.trash_root)
    final_question = output_dir / f"{group.canonical_name}_习题.pdf"
    final_answer = output_dir / f"{group.canonical_name}_答案.pdf"
    group.final_question_pdf = move_artifact(question_artifact, final_question)
    group.final_answer_pdf = move_artifact(answer_artifact, final_answer)
    group.output_dir = output_dir
    group.status = Stage0Status.COMPLETED
    return True


def _prepare_final_side(
    context: Stage0Context,
    group: BookGroup,
    doc_role: DocRole,
    candidates: list[Path],
) -> Path | None:
    if not candidates:
        return None
    if len(candidates) == 1:
        return candidates[0]
    output_path = context.merge_root / group.canonical_name / f"final_{group.canonical_name}_{doc_role.cn_suffix}.pdf"
    merge_pdfs_to_path(candidates, output_path)
    return output_path


def _route_unit(unit: ClassifiedUnit, category_dir: Path, moved_units: set[str]) -> None:
    if unit.unit_id in moved_units:
        return
    moved = False
    for path in _materialized_paths_for_unit(unit):
        if path.exists():
            move_to_category(path, category_dir)
            moved = True
    if not moved and unit.source_path.exists():
        move_to_category(unit.source_path, category_dir)
    moved_units.add(unit.unit_id)


def _consume_source_unit(
    unit: ClassifiedUnit,
    context: Stage0Context,
    moved_units: set[str],
    protected_paths: set[Path],
) -> None:
    if unit.unit_id in moved_units:
        return
    for path in _materialized_paths_for_unit(unit):
        if path.exists() and not _is_protected_path(path, protected_paths):
            move_to_trash(path, context.trash_root)
    if unit.source_path.exists() and not _is_protected_path(unit.source_path, protected_paths):
        move_to_trash(unit.source_path, context.trash_root)
    moved_units.add(unit.unit_id)


def _materialized_paths_for_unit(unit: ClassifiedUnit) -> list[Path]:
    if unit.source_path.exists():
        return [unit.source_path]
    unique_paths: list[Path] = []
    seen: set[Path] = set()
    for pdf_path in unit.pdf_paths:
        if pdf_path in seen:
            continue
        seen.add(pdf_path)
        unique_paths.append(pdf_path)
    return unique_paths


def _protected_group_paths(group: BookGroup) -> set[Path]:
    protected: set[Path] = set()
    if group.output_dir is not None:
        protected.add(group.output_dir)
    if group.final_question_pdf is not None:
        protected.add(group.final_question_pdf)
    if group.final_answer_pdf is not None:
        protected.add(group.final_answer_pdf)
    return protected


def _is_protected_path(path: Path, protected_paths: set[Path]) -> bool:
    for protected in protected_paths:
        if path == protected:
            return True
        if protected.is_file():
            continue
        try:
            path.relative_to(protected)
            return True
        except ValueError:
            continue
    return False
