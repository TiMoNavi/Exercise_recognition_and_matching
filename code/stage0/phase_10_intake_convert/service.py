from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from stage0.models import PreparedUnit, Stage0Context, Stage0RunRecord, Stage0Status, TopLevelUnit
from stage0.phase_10_intake_convert.conversion import (
    list_office_documents,
    list_pdf_documents,
    convert_office_document,
)
from stage0.phase_10_intake_convert.sampling import sample_pdf
from stage0.record import finish_phase, start_phase, write_record

RESERVED_NAMES = {"匹配失败文档", "待人工确认"}


def run(context: Stage0Context, record: Stage0RunRecord) -> list[PreparedUnit]:
    phase_name = "phase_10_intake_convert"
    start_phase(record, phase_name, "scan top-level units and convert office docs")
    units = [_build_top_level_unit(index, path) for index, path in enumerate(_iter_units(context.input_root), start=1)]
    prepared_units = [_pending_prepared_unit(unit) for unit in units]
    record.units = prepared_units[:]
    record.progress.update(
        {
            "phase_item_kind": "unit",
            "phase_item_total": len(units),
            "phase_item_completed": 0,
        }
    )
    write_record(record)

    if context.workers <= 1 or len(units) <= 1:
        for index, unit in enumerate(units):
            prepared_units[index] = _prepare_unit(unit)
            record.units = prepared_units[:]
            record.progress["phase_item_completed"] = index + 1
            write_record(record)
    else:
        completed = 0
        with ThreadPoolExecutor(max_workers=max(1, context.workers)) as executor:
            futures = {
                executor.submit(_prepare_unit, unit): index
                for index, unit in enumerate(units)
            }
            for future in as_completed(futures):
                index = futures[future]
                prepared_units[index] = future.result()
                completed += 1
                record.units = prepared_units[:]
                record.progress["phase_item_completed"] = completed
                write_record(record)

    record.units = prepared_units
    ready_count = sum(1 for unit in prepared_units if unit.status is Stage0Status.READY)
    manual_count = sum(1 for unit in prepared_units if unit.status is Stage0Status.MANUAL_REVIEW)
    finish_phase(
        record,
        phase_name,
        status="completed",
        message=f"prepared {len(prepared_units)} units",
        details={"unit_count": len(prepared_units), "ready_count": ready_count, "manual_review_count": manual_count},
    )
    return prepared_units


def _iter_units(input_root: Path) -> list[Path]:
    return sorted(
        (
            child
            for child in input_root.iterdir()
            if child.name not in RESERVED_NAMES
        ),
        key=lambda item: item.name.lower(),
    )


def _build_top_level_unit(index: int, source_path: Path) -> TopLevelUnit:
    return TopLevelUnit(
        unit_id=f"unit_{index:04d}",
        source_path=source_path,
        unit_type="directory" if source_path.is_dir() else "file",
        original_name=source_path.name,
    )


def _prepare_unit(unit: TopLevelUnit) -> PreparedUnit:
    prepared = PreparedUnit(
        unit_id=unit.unit_id,
        source_path=unit.source_path,
        unit_type=unit.unit_type,
        original_name=unit.original_name,
    )
    office_docs = list_office_documents(unit.source_path)
    for office_doc in office_docs:
        conversion = convert_office_document(office_doc)
        prepared.conversion_records.append(conversion)
        if conversion.status != "converted":
            prepared.status = Stage0Status.MANUAL_REVIEW
            prepared.errors.append(conversion.error or f"Failed to convert {office_doc.name}")

    if prepared.status is Stage0Status.MANUAL_REVIEW:
        return prepared

    pdf_paths = list_pdf_documents(unit.source_path)
    if not pdf_paths:
        pdf_paths = [
            conversion.output_path
            for conversion in prepared.conversion_records
            if conversion.output_path is not None and conversion.output_path.exists()
        ]
    if not pdf_paths:
        prepared.status = Stage0Status.MANUAL_REVIEW
        prepared.errors.append("No PDF documents were found after conversion.")
        return prepared

    prepared.pdf_paths = pdf_paths
    prepared.samples = [sample_pdf(pdf_path) for pdf_path in pdf_paths]
    prepared.status = Stage0Status.READY
    return prepared


def _pending_prepared_unit(unit: TopLevelUnit) -> PreparedUnit:
    return PreparedUnit(
        unit_id=unit.unit_id,
        source_path=unit.source_path,
        unit_type=unit.unit_type,
        original_name=unit.original_name,
        status=Stage0Status.PENDING,
    )
