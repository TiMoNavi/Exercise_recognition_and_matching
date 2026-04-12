from __future__ import annotations

import copy
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from stage0.models import BookGroup, ClassifiedUnit, DocRole, Stage0Context, Stage0RunRecord, Stage0Status
from stage0.phase_20_classify_pair.service import _role_hint_from_name_and_samples
from stage0.phase_30_merge.service import merge_pdfs_to_path
from stage0.phase_40_recover_split.boundary_scan import split_question_and_answer_pdf
from stage0.record import finish_phase, start_phase, write_record


def run(
    context: Stage0Context,
    record: Stage0RunRecord,
    classified_units: list[ClassifiedUnit],
    groups: list[BookGroup],
) -> tuple[list[ClassifiedUnit], list[BookGroup]]:
    phase_name = "phase_40_recover_split"
    start_phase(record, phase_name, "split explicit mixed PDFs")

    updated_groups = groups[:]
    target_indexes = [
        index
        for index, group in enumerate(groups)
        if group.status in {Stage0Status.NEEDS_SPLIT, Stage0Status.MATCHED} and group.question_and_answer_units
    ]
    record.groups = updated_groups[:]
    record.progress.update(
        {
            "phase_item_kind": "group",
            "phase_item_total": len(target_indexes),
            "phase_item_completed": 0,
        }
    )
    write_record(record)

    if context.workers <= 1 or len(target_indexes) <= 1:
        for completed, index in enumerate(target_indexes, start=1):
            updated_groups[index] = _split_group_worker(context, copy.deepcopy(groups[index]))
            record.groups = updated_groups[:]
            record.progress["phase_item_completed"] = completed
            write_record(record)
    else:
        completed = 0
        with ThreadPoolExecutor(max_workers=max(1, context.workers)) as executor:
            futures = {
                executor.submit(_split_group_worker, context, copy.deepcopy(groups[index])): index
                for index in target_indexes
            }
            for future in as_completed(futures):
                index = futures[future]
                updated_groups[index] = future.result()
                completed += 1
                record.groups = updated_groups[:]
                record.progress["phase_item_completed"] = completed
                write_record(record)

    for group in updated_groups:
        if group.status is Stage0Status.MATCHED and group.question_outputs and group.answer_outputs:
            group.status = Stage0Status.COMPLETED
        elif group.status is Stage0Status.NEEDS_SPLIT and group.question_outputs and group.answer_outputs:
            group.status = Stage0Status.COMPLETED

    record.units = classified_units
    record.groups = updated_groups
    finish_phase(
        record,
        phase_name,
        status="completed",
        message="recover/split phase completed",
        details={"group_count": len(groups)},
    )
    return classified_units, updated_groups


def _split_group_units(
    context: Stage0Context,
    group: BookGroup,
    *,
    model_client=None,
) -> None:
    active_model_client = model_client or context.model_client
    for unit in list(group.question_and_answer_units):
        if len(unit.pdf_paths) > 1:
            if _split_directory_like_unit(context, group, unit):
                continue
            group.status = Stage0Status.MANUAL_REVIEW
            group.errors.append(f"Mixed unit could not be separated by explicit filenames: {unit.source_path}")
            return
        if len(unit.pdf_paths) != 1:
            group.status = Stage0Status.MANUAL_REVIEW
            group.errors.append(f"Mixed unit must contain exactly one PDF: {unit.source_path}")
            return
        pdf_path = unit.pdf_paths[0]
        split_root = context.split_root / group.canonical_name
        question_output = split_root / f"{unit.unit_id}_question.pdf"
        answer_output = split_root / f"{unit.unit_id}_answer.pdf"
        plan = split_question_and_answer_pdf(active_model_client, pdf_path, question_output, answer_output)
        group.split_plans.append(plan)
        if plan.status != "completed" or plan.question_output_pdf is None or plan.answer_output_pdf is None:
            group.status = Stage0Status.MANUAL_REVIEW
            group.errors.append(plan.reason)
            return
        group.question_outputs.append(plan.question_output_pdf)
        group.answer_outputs.append(plan.answer_output_pdf)
    if group.question_outputs and group.answer_outputs:
        group.status = Stage0Status.COMPLETED


def _split_group_worker(context: Stage0Context, group: BookGroup) -> BookGroup:
    model_client = None
    if context.model_client_factory is not None:
        model_client = context.model_client_factory()
    try:
        _split_group_units(context, group, model_client=model_client)
        return group
    finally:
        if model_client is not None and hasattr(model_client, "close"):
            model_client.close()


def _split_directory_like_unit(context: Stage0Context, group: BookGroup, unit: ClassifiedUnit) -> bool:
    question_paths: list[Path] = []
    answer_paths: list[Path] = []
    unknown_paths: list[Path] = []
    for pdf_path, sample in zip(unit.pdf_paths, unit.samples, strict=False):
        role = _role_hint_from_name_and_samples(pdf_path.name, sample)
        if role is DocRole.QUESTION:
            question_paths.append(pdf_path)
        elif role is DocRole.ANSWER:
            answer_paths.append(pdf_path)
        else:
            unknown_paths.append(pdf_path)

    # Common real-world shape: one explicit answer/analysis PDF plus one or more
    # unlabeled "main book" PDFs. Treat the unlabeled remainder as question-side
    # when the answer-side is uniquely identified.
    if not question_paths and answer_paths and unknown_paths:
        question_paths.extend(unknown_paths)
        unknown_paths = []

    if not answer_paths or (not question_paths and unknown_paths):
        return False
    question_output = _materialize_side_output(context, group, unit, DocRole.QUESTION, question_paths)
    answer_output = _materialize_side_output(context, group, unit, DocRole.ANSWER, answer_paths)
    group.question_outputs.append(question_output)
    group.answer_outputs.append(answer_output)
    return True


def _materialize_side_output(
    context: Stage0Context,
    group: BookGroup,
    unit: ClassifiedUnit,
    doc_role: DocRole,
    input_paths: list[Path],
) -> Path:
    split_root = context.split_root / group.canonical_name
    output_path = split_root / f"{unit.unit_id}_{doc_role.cn_suffix}.pdf"
    merge_pdfs_to_path(input_paths, output_path)
    return output_path
