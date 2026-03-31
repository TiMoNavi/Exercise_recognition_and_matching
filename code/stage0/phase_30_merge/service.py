from __future__ import annotations

import copy
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import fitz

from stage0.models import BookGroup, DocRole, MergePlan, Stage0Context, Stage0RunRecord, Stage0Status
from stage0.phase_30_merge.ordering import order_pdfs
from stage0.record import finish_phase, start_phase, write_record


def run(context: Stage0Context, record: Stage0RunRecord, groups: list[BookGroup]) -> list[BookGroup]:
    phase_name = "phase_30_merge"
    start_phase(record, phase_name, "merge same-side PDFs for matched groups")
    merged_groups = groups[:]
    target_indexes = [index for index, group in enumerate(groups) if group.status is Stage0Status.MATCHED]
    record.groups = merged_groups[:]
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
            merged_groups[index] = _merge_group(context, copy.deepcopy(groups[index]))
            record.groups = merged_groups[:]
            record.progress["phase_item_completed"] = completed
            write_record(record)
    else:
        completed = 0
        with ThreadPoolExecutor(max_workers=max(1, context.workers)) as executor:
            futures = {
                executor.submit(_merge_group, context, copy.deepcopy(groups[index])): index
                for index in target_indexes
            }
            for future in as_completed(futures):
                index = futures[future]
                merged_groups[index] = future.result()
                completed += 1
                record.groups = merged_groups[:]
                record.progress["phase_item_completed"] = completed
                write_record(record)

    record.groups = merged_groups
    finish_phase(
        record,
        phase_name,
        status="completed",
        message="merge phase completed",
        details={"group_count": len(groups)},
    )
    return merged_groups


def merge_pdfs_to_path(input_paths: list[Path], output_path: Path) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    if output_path.exists():
        output_path.unlink()
    target = fitz.open()
    try:
        for input_path in input_paths:
            source = fitz.open(input_path)
            try:
                target.insert_pdf(source)
            finally:
                source.close()
        target.save(output_path)
    finally:
        target.close()


def _merge_group_side(context: Stage0Context, group: BookGroup, doc_role: DocRole) -> None:
    units = group.question_units if doc_role is DocRole.QUESTION else group.answer_units
    input_pdfs = _flatten_pdf_paths(units)
    if not input_pdfs:
        return

    output_path = context.merge_root / group.canonical_name / f"{group.canonical_name}_{doc_role.cn_suffix}.pdf"
    plan = MergePlan(
        canonical_name=group.canonical_name,
        doc_role=doc_role,
        input_pdfs=input_pdfs[:],
    )
    ordered_pdfs, error, ordering_details = order_pdfs(input_pdfs)
    plan.ordering_details = ordering_details
    if error:
        plan.status = "failed"
        plan.reason = error
        group.merge_plans.append(plan)
        group.status = Stage0Status.MANUAL_REVIEW
        group.errors.append(error)
        return

    assert ordered_pdfs is not None
    plan.ordered_pdfs = ordered_pdfs
    try:
        merge_pdfs_to_path(ordered_pdfs, output_path)
    except Exception as exc:
        plan.status = "failed"
        plan.reason = f"Merge failed: {exc}"
        group.merge_plans.append(plan)
        group.status = Stage0Status.MANUAL_REVIEW
        group.errors.append(plan.reason)
        return

    plan.status = "completed"
    plan.output_pdf = output_path
    group.merge_plans.append(plan)
    if doc_role is DocRole.QUESTION:
        group.question_outputs = [output_path]
    else:
        group.answer_outputs = [output_path]


def _merge_group(context: Stage0Context, group: BookGroup) -> BookGroup:
    _merge_group_side(context, group, DocRole.QUESTION)
    _merge_group_side(context, group, DocRole.ANSWER)
    return group


def _flatten_pdf_paths(units) -> list[Path]:
    pdf_paths: list[Path] = []
    for unit in units:
        pdf_paths.extend(unit.pdf_paths)
    return pdf_paths
