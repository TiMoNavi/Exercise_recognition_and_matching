from __future__ import annotations

import sys
from pathlib import Path


CODE_ROOT = Path(__file__).resolve().parents[1] / "code"
if str(CODE_ROOT) not in sys.path:
    sys.path.insert(0, str(CODE_ROOT))

from stage2.phase_50_finalize.renderers import render_skeleton_markdown
from stage3.skeleton_parser import parse_skeleton_markdown


def test_stage2_skeleton_markdown_is_parseable_by_stage3(tmp_path: Path) -> None:
    payload = {
        "document_title": "ContractBook",
        "tree": [
            {
                "node_id": "node_0001",
                "text": "Chapter One",
                "level": 1,
                "page_refs": ["2", "8"],
                "children": [
                    {
                        "node_id": "node_0002",
                        "text": "Topic A",
                        "level": 2,
                        "page_refs": ["4", "10"],
                        "children": [],
                    },
                    {
                        "node_id": "node_0003",
                        "text": "Topic B",
                        "level": 2,
                        "page_refs": ["P066"],
                        "children": [],
                    },
                ],
            }
        ],
    }

    skeleton_path = tmp_path / "ContractBook_skeleton.md"
    skeleton_path.write_text(render_skeleton_markdown(payload), encoding="utf-8")

    rendered = skeleton_path.read_text(encoding="utf-8")
    parsed = parse_skeleton_markdown(skeleton_path, fallback_title="FallbackBook")

    assert "<!-- {" in rendered
    assert '"outline_id": "node_0001"' in rendered
    assert parsed.document_title == "ContractBook"
    assert [slot.outline_id for slot in parsed.slots] == ["node_0001", "node_0002", "node_0003"]
    assert parsed.slots[0].refs == {"ref_1": 2, "ref_2": 8}
    assert parsed.slots[0].active_ref == {"ref_1": 2}
    assert parsed.slots[0].start_page_no == 2
    assert parsed.slots[2].refs == {}
    assert parsed.slots[2].active_ref == {}
    assert [slot.outline_id for slot in parsed.transcription_slots] == ["node_0002", "node_0003"]
