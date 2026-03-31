from __future__ import annotations

from shutil import copy2

from stage3.models import ParsedSkeleton, Stage3Context, Stage3RunRecord
from stage3.record import finish_phase, start_phase
from stage3.skeleton_parser import parse_skeleton_markdown


def run(context: Stage3Context, record: Stage3RunRecord) -> ParsedSkeleton:
    phase_name = "phase_10_prepare_outline"
    start_phase(record, phase_name, "parsing skeleton markdown")
    parsed = parse_skeleton_markdown(context.skeleton_md, fallback_title=context.book_name)
    skeleton_snapshot_path = context.output_dir / context.skeleton_md.name
    skeleton_snapshot_path.parent.mkdir(parents=True, exist_ok=True)
    copy2(context.skeleton_md, skeleton_snapshot_path)
    finish_phase(
        record,
        phase_name,
        status="completed",
        message=f"parsed {len(parsed.slots)} outline slots and {len(parsed.transcription_slots)} transcription slots",
        details={
            "document_title": parsed.document_title,
            "slot_count": len(parsed.slots),
            "transcription_slot_count": len(parsed.transcription_slots),
            "first_outline_id": parsed.slots[0].outline_id if parsed.slots else None,
            "first_transcription_outline_id": parsed.transcription_slots[0].outline_id if parsed.transcription_slots else None,
            "skeleton_snapshot_path": str(skeleton_snapshot_path),
        },
    )
    return parsed
