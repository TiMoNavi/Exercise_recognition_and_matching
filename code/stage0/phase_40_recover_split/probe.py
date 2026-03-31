from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

import fitz

from stage0.models import DocRole
from stage0.phase_10_intake_convert.sampling import read_page_count, read_page_text


@dataclass(slots=True)
class DoubleProbeResult:
    is_mixed: bool
    front_page_no: int
    tail_page_no: int
    front_role: DocRole
    tail_role: DocRole
    reason: str


def detect_question_and_answer(model_client, pdf_path: Path, current_role: DocRole) -> DoubleProbeResult:
    del current_role
    page_count = read_page_count(pdf_path)
    front_page_no = min(30, page_count)
    tail_page_no = max(page_count - 10, 1)
    front_role = classify_page_role(model_client, pdf_path, front_page_no)
    tail_role = classify_page_role(model_client, pdf_path, tail_page_no)

    if front_role is DocRole.QUESTION and tail_role is DocRole.ANSWER:
        return DoubleProbeResult(
            is_mixed=True,
            front_page_no=front_page_no,
            tail_page_no=tail_page_no,
            front_role=front_role,
            tail_role=tail_role,
            reason="front probe looks like question-side and tail probe looks like answer-side",
        )

    return DoubleProbeResult(
        is_mixed=False,
        front_page_no=front_page_no,
        tail_page_no=tail_page_no,
        front_role=front_role,
        tail_role=tail_role,
        reason="double probe did not show a stable question-to-answer transition",
    )


def classify_page_role(model_client, pdf_path: Path, page_no: int) -> DocRole:
    page_text = read_page_text(pdf_path, page_no)
    prompt_text = (
        "判断这一页更像习题页、答案页，还是无法判断。\n"
        "只返回 role=question / answer / unknown。\n"
        "若文本摘要为空，请优先根据附图中的题号、解析区、答案区、版式特征判断。\n"
        f"页码: {page_no}\n"
        f"文本摘要: {page_text}"
    )

    with TemporaryDirectory(prefix="stage0_page_probe_") as temp_dir:
        image_paths: list[Path] | None = None
        if not page_text.strip():
            image_path = Path(temp_dir) / f"{pdf_path.stem}_page_{page_no}.png"
            _render_page_image(pdf_path, page_no, image_path)
            image_paths = [image_path]

        result = model_client.create_structured(
            task_name="stage0_page_role",
            prompt_text=prompt_text,
            schema_name="stage0_page_role",
            schema={
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "role": {"type": "string", "enum": ["question", "answer", "unknown"]},
                    "reason": {"type": "string"},
                },
                "required": ["role", "reason"],
            },
            image_paths=image_paths,
            metadata={
                "pdf_name": pdf_path.name,
                "page_no": page_no,
                "page_text": page_text,
            },
        )

    role_name = str(result.get("role", "unknown")).strip()
    if role_name == "question":
        return DocRole.QUESTION
    if role_name == "answer":
        return DocRole.ANSWER
    return DocRole.UNKNOWN


def _render_page_image(pdf_path: Path, page_no: int, output_path: Path) -> None:
    document = fitz.open(pdf_path)
    try:
        page = document.load_page(page_no - 1)
        pixmap = page.get_pixmap(matrix=fitz.Matrix(2, 2), alpha=False)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        pixmap.save(output_path)
    finally:
        document.close()
