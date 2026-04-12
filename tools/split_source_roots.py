from __future__ import annotations

import argparse
import json
import math
import shutil
from dataclasses import dataclass
from pathlib import Path

SUBJECT_ORDER = ["语文", "数学", "英语", "物理", "化学", "生物", "政治", "历史", "地理"]
RESERVED_DIRS = {"待人工确认", "匹配失败文档"}
EXAM_TOKENS = ("试卷", "真题", "试题")


@dataclass(slots=True)
class BatchPlan:
    root_name: str
    subject: str
    batch_index: int
    batch_count: int
    book_names: list[str]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Split a large source_file into multiple source roots by subject.")
    parser.add_argument("--input-root", type=Path, default=Path("source_file"))
    parser.add_argument("--output-prefix", type=str, default="source_file")
    parser.add_argument("--manifest-json", type=Path, default=Path("tmp") / "source_root_batches.json")
    parser.add_argument("--manifest-md", type=Path, default=Path("docs") / "source_root_batches.md")
    parser.add_argument("--execute", action="store_true")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    input_root = args.input_root.resolve()
    batch_plan = build_plan(input_root, args.output_prefix)

    manifest = build_manifest(input_root, batch_plan)
    args.manifest_json.parent.mkdir(parents=True, exist_ok=True)
    args.manifest_json.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8-sig")
    args.manifest_md.parent.mkdir(parents=True, exist_ok=True)
    args.manifest_md.write_text(render_markdown(manifest), encoding="utf-8-sig")

    print(render_summary(manifest))
    if not args.execute:
        return

    execute_plan(input_root, batch_plan)
    print("\nMoved directories into split source roots.")
    print(f"JSON manifest: {args.manifest_json}")
    print(f"Markdown manifest: {args.manifest_md}")


def build_plan(input_root: Path, output_prefix: str) -> list[BatchPlan]:
    book_dirs = [
        path
        for path in input_root.iterdir()
        if path.is_dir() and path.name not in RESERVED_DIRS and is_exam_paper_dir(path.name)
    ]
    subject_map: dict[str, list[str]] = {subject: [] for subject in SUBJECT_ORDER}
    for path in sorted(book_dirs, key=lambda item: item.name):
        subject = detect_subject(path.name)
        subject_map[subject].append(path.name)

    plan: list[BatchPlan] = []
    root_index = 1
    for subject in SUBJECT_ORDER:
        names = subject_map[subject]
        batch_count = choose_batch_count(len(names))
        chunks = split_evenly(names, batch_count)
        for chunk_index, chunk in enumerate(chunks, start=1):
            plan.append(
                BatchPlan(
                    root_name=f"{output_prefix}{root_index}",
                    subject=subject,
                    batch_index=chunk_index,
                    batch_count=batch_count,
                    book_names=chunk,
                )
            )
            root_index += 1
    return plan


def build_manifest(input_root: Path, batch_plan: list[BatchPlan]) -> dict[str, object]:
    batches: list[dict[str, object]] = []
    for batch in batch_plan:
        batches.append(
            {
                "root_name": batch.root_name,
                "subject": batch.subject,
                "batch_index": batch.batch_index,
                "batch_count": batch.batch_count,
                "book_count": len(batch.book_names),
                "books": batch.book_names,
                "path": str(input_root.parent / batch.root_name),
            }
        )
    return {
        "root_count": len(batches),
        "total_book_count": sum(len(batch.book_names) for batch in batch_plan),
        "batches": batches,
    }


def render_markdown(manifest: dict[str, object]) -> str:
    lines = [
        "# Source Root Batches",
        "",
        f"- Root count: {manifest['root_count']}",
        f"- Total book count: {manifest['total_book_count']}",
        "",
        "| Root | Subject | Batch | Books |",
        "| --- | --- | --- | ---: |",
    ]
    batches = manifest["batches"]
    assert isinstance(batches, list)
    for batch in batches:
        assert isinstance(batch, dict)
        lines.append(
            f"| `{batch['root_name']}` | {batch['subject']} | "
            f"{batch['batch_index']}/{batch['batch_count']} | {batch['book_count']} |"
        )
    lines.append("")
    for batch in batches:
        assert isinstance(batch, dict)
        lines.append(f"## {batch['root_name']} - {batch['subject']} {batch['batch_index']}/{batch['batch_count']}")
        lines.append("")
        books = batch["books"]
        assert isinstance(books, list)
        for book in books:
            lines.append(f"- {book}")
        lines.append("")
    return "\n".join(lines)


def render_summary(manifest: dict[str, object]) -> str:
    lines = [
        f"Planned source roots: {manifest['root_count']}",
        f"Total books: {manifest['total_book_count']}",
    ]
    batches = manifest["batches"]
    assert isinstance(batches, list)
    for batch in batches:
        assert isinstance(batch, dict)
        lines.append(
            f"- {batch['root_name']}: {batch['subject']} "
            f"{batch['batch_index']}/{batch['batch_count']} ({batch['book_count']} books)"
        )
    return "\n".join(lines)


def execute_plan(input_root: Path, batch_plan: list[BatchPlan]) -> None:
    project_root = input_root.parent.resolve()
    created_roots: set[Path] = set()
    for batch in batch_plan:
        target_root = (input_root.parent / batch.root_name).resolve()
        assert_within_project(project_root, target_root)
        if target_root.exists():
            raise FileExistsError(f"Target root already exists: {target_root}")
        target_root.mkdir(parents=True, exist_ok=False)
        created_roots.add(target_root)
        for book_name in batch.book_names:
            source_path = (input_root / book_name).resolve()
            target_path = (target_root / book_name).resolve()
            assert_direct_child(input_root.resolve(), source_path)
            assert_direct_child(target_root, target_path)
            shutil.move(str(source_path), str(target_path))

    for reserved_name in sorted(RESERVED_DIRS):
        reserved_dir = input_root / reserved_name
        if reserved_dir.exists():
            continue
        reserved_dir.mkdir(parents=True, exist_ok=True)


def assert_within_project(project_root: Path, path: Path) -> None:
    path.relative_to(project_root)


def assert_direct_child(parent: Path, child: Path) -> None:
    if child.parent != parent:
        raise ValueError(f"Refusing to move non-direct child path: {child}")


def detect_subject(book_name: str) -> str:
    matches = [subject for subject in SUBJECT_ORDER if subject in book_name]
    if len(matches) != 1:
        raise ValueError(f"Could not detect a single subject for: {book_name}")
    return matches[0]


def is_exam_paper_dir(book_name: str) -> bool:
    return any(token in book_name for token in EXAM_TOKENS)


def choose_batch_count(book_count: int) -> int:
    if book_count <= 0:
        return 1
    if book_count <= 50:
        return 2
    return 3


def split_evenly(items: list[str], batch_count: int) -> list[list[str]]:
    if batch_count <= 1:
        return [items[:]]
    chunk_size = math.ceil(len(items) / batch_count)
    chunks = [items[index : index + chunk_size] for index in range(0, len(items), chunk_size)]
    while len(chunks) < batch_count:
        chunks.append([])
    return [chunk for chunk in chunks if chunk]


if __name__ == "__main__":
    main()
