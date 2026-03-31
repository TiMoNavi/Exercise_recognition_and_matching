from __future__ import annotations

from pathlib import Path
from typing import Any, Sequence

from GPT.client import StructuredModelClient
from stage1.json_io import write_json
from stage2.models import Stage2Context, Stage2RunRecord
from stage2.phase_30_build_tree.prompts import render_detect_level_patterns_prompt
from stage2.phase_30_build_tree.schemas import DETECT_LEVEL_PATTERNS_SCHEMA
from stage2.record import finish_phase, start_phase


def run(
    context: Stage2Context,
    record: Stage2RunRecord,
    *,
    model_client: StructuredModelClient,
    merged_path: Path,
) -> dict[str, Any]:
    phase_name = "phase_30_detect_level_patterns"
    start_phase(record, phase_name, "detecting catalogue level patterns")

    merged_text = merged_path.read_text(encoding="utf-8")
    prompt_text = render_detect_level_patterns_prompt(book_name=context.book_name, merged_raw_markdown=merged_text)
    parsed = model_client.create_structured(
        task_name="stage2_detect_level_patterns",
        prompt_text=prompt_text,
        schema_name="stage2_detect_level_patterns",
        schema=DETECT_LEVEL_PATTERNS_SCHEMA,
        metadata={"book_name": context.book_name, "source_markdown": str(merged_path)},
    )

    level_patterns = _normalize_level_patterns(parsed.get("level_patterns", []))
    page_ref_rules = _normalize_page_ref_rules(parsed.get("page_ref_rules", []))
    warnings = _normalize_warning_list(parsed.get("warnings", []))
    for warning in warnings:
        if warning not in record.warnings:
            record.warnings.append(warning)

    rules_payload = {
        "document_title": context.book_name,
        "source_markdown": str(merged_path),
        "level_patterns": level_patterns,
        "page_ref_rules": page_ref_rules,
        "warnings": warnings,
    }
    rules_path = context.output_dir / "question_dictionary_rules.json"
    write_json(rules_path, rules_payload)

    finish_phase(
        record,
        phase_name,
        status="completed",
        message="detected catalogue level patterns",
        details={
            "rules_path": str(rules_path),
            "level_pattern_count": len(level_patterns),
            "page_ref_rule_count": len(page_ref_rules),
            "warning_count": len(warnings),
        },
    )
    return rules_payload


def _normalize_level_patterns(value: object) -> list[dict[str, Any]]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        return []
    merged_by_level: dict[int, dict[str, Any]] = {}
    for item in value:
        if not isinstance(item, dict):
            continue
        try:
            level = int(item.get("level", 0))
        except (TypeError, ValueError):
            continue
        if level < 1 or level > 4:
            continue
        entry = merged_by_level.setdefault(
            level,
            {
                "level": level,
                "level_name": f"level_{level}",
                "patterns": [],
                "description": "",
            },
        )
        level_name = str(item.get("level_name", "")).strip()
        if level_name == f"level_{level}":
            entry["level_name"] = level_name
        patterns = item.get("patterns", [])
        if isinstance(patterns, Sequence) and not isinstance(patterns, (str, bytes)):
            for pattern in patterns:
                text = str(pattern).strip()
                if text and text not in entry["patterns"]:
                    entry["patterns"].append(text)
        description = str(item.get("description", "")).strip()
        if description and not entry["description"]:
            entry["description"] = description
    return [merged_by_level[level] for level in sorted(merged_by_level)]


def _normalize_page_ref_rules(value: object) -> list[dict[str, Any]]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        return []
    normalized: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, tuple[str, ...]]] = set()
    for item in value:
        if not isinstance(item, dict):
            continue
        rule_name = str(item.get("rule_name") or item.get("label") or item.get("name") or "").strip()
        description = str(item.get("description", "")).strip()
        examples_value = item.get("examples", [])
        examples: list[str] = []
        if isinstance(examples_value, Sequence) and not isinstance(examples_value, (str, bytes)):
            for example in examples_value:
                text = str(example).strip()
                if text and text not in examples:
                    examples.append(text)
        if not rule_name and not examples and not description:
            continue
        key = (rule_name, tuple(examples))
        if key in seen_keys:
            continue
        seen_keys.add(key)
        normalized.append(
            {
                "rule_name": rule_name,
                "examples": examples,
                "description": description,
            }
        )
    return normalized


def _normalize_warning_list(value: object) -> list[str]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        return []
    warnings: list[str] = []
    for item in value:
        text = str(item).strip()
        if text and text not in warnings:
            warnings.append(text)
    return warnings
