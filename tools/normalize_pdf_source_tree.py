from __future__ import annotations

import argparse
import json
import re
import shutil
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from difflib import SequenceMatcher
from pathlib import Path

import fitz

QUESTION_TOKENS = ("空白卷", "原卷版")
ANSWER_TOKENS = ("解析卷", "解析版", "答案卷", "答案版", "答案")
QUESTION_FIRST_TOKENS = ("听力试题",)
COPY_SUFFIX_RE = re.compile(r"(?:\(\d+\)|（\d+）)$")
SPACE_RE = re.compile(r"\s+")
INVALID_PATH_CHARS_RE = re.compile(r'[<>:"/\\|?*]+')
LEADING_NOISE_RE = re.compile(r"^(?:精品解析[:：]\s*)")
TRAILING_ROLE_PATTERNS = (
    re.compile(r"（空白卷）$"),
    re.compile(r"（原卷版）$"),
    re.compile(r"（解析卷卷）$"),
    re.compile(r"（解析卷）$"),
    re.compile(r"（解析版）$"),
    re.compile(r"（答案卷）$"),
    re.compile(r"（答案版）$"),
    re.compile(r"（答案）$"),
    re.compile(r"【原卷版】$"),
    re.compile(r"【解析版】$"),
    re.compile(r"原卷版$"),
    re.compile(r"解析版$"),
    re.compile(r"答案卷$"),
    re.compile(r"答案版$"),
    re.compile(r"答案$"),
)


@dataclass(slots=True)
class SourceSet:
    source_label: str
    pdf_paths: list[Path]
    question_paths: list[Path]
    answer_paths: list[Path]
    unknown_paths: list[Path]
    book_name: str
    warnings: list[str] = field(default_factory=list)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Manually normalize source_file/PDF style trees.")
    parser.add_argument("--source-container", type=Path, default=Path("source_file") / "PDF")
    parser.add_argument("--output-root", type=Path, default=Path("source_file"))
    parser.add_argument("--backup-root", type=Path, default=Path("workspace") / "_pdf_backup")
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--json", action="store_true")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    source_container = args.source_container.resolve()
    output_root = args.output_root.resolve()
    backup_root = args.backup_root.resolve()

    source_root = source_container / "PDF"
    if not source_root.exists():
        raise FileNotFoundError(f"Source data root was not found: {source_root}")

    source_sets = discover_source_sets(source_root)
    plan = build_plan(source_sets, output_root)

    if args.json:
        print(json.dumps(plan, ensure_ascii=False, indent=2))
    else:
        print(render_summary(plan))

    if not args.execute:
        return

    backup_dir = move_to_backup(source_container, backup_root)
    backup_source_root = backup_dir / "PDF"
    refreshed_sets = discover_source_sets(backup_source_root)
    refreshed_plan = build_plan(refreshed_sets, output_root)
    materialize_plan(refreshed_plan, output_root)

    completion = {
        "backup_dir": str(backup_dir),
        "created_book_count": len(refreshed_plan["books"]),
        "warning_count": len(refreshed_plan["warnings"]),
    }
    if args.json:
        print(json.dumps(completion, ensure_ascii=False, indent=2))
    else:
        print("\nExecution complete.")
        print(json.dumps(completion, ensure_ascii=False, indent=2))


def discover_source_sets(source_root: Path) -> list[SourceSet]:
    source_sets: list[SourceSet] = []
    for top_dir in sorted((path for path in source_root.iterdir() if path.is_dir()), key=lambda item: item.name):
        top_level_pdfs = sorted(_pdf_children(top_dir), key=lambda item: item.name)
        top_level_dirs = sorted((path for path in top_dir.iterdir() if path.is_dir()), key=lambda item: item.name)

        if top_level_pdfs and top_level_dirs:
            source_sets.append(
                build_source_set(
                    source_label=str(top_dir.relative_to(source_root)),
                    pdf_paths=top_level_pdfs,
                    fallback_name=top_dir.name,
                    extra_warnings=["Folder mixes direct PDFs and child directories; treated as one set."],
                )
            )
            continue

        if top_level_pdfs:
            source_sets.extend(_discover_flat_sets(source_root, top_dir, top_level_pdfs))
            continue

        for leaf_dir in top_level_dirs:
            leaf_pdfs = sorted(_pdf_children(leaf_dir), key=lambda item: item.name)
            nested_dirs = [path for path in leaf_dir.iterdir() if path.is_dir()]
            warnings: list[str] = []
            if nested_dirs:
                warnings.append("Leaf folder still contains nested directories; only immediate PDFs were used.")
            if not leaf_pdfs:
                warnings.append("Leaf folder contains no PDFs and was skipped.")
                continue
            source_sets.append(
                build_source_set(
                    source_label=str(leaf_dir.relative_to(source_root)),
                    pdf_paths=leaf_pdfs,
                    fallback_name=leaf_dir.name,
                    extra_warnings=warnings,
                )
            )
    return source_sets


def _discover_flat_sets(source_root: Path, top_dir: Path, pdf_paths: list[Path]) -> list[SourceSet]:
    grouped: dict[str, list[Path]] = defaultdict(list)
    for pdf_path in pdf_paths:
        grouped[normalize_pair_key(pdf_path.stem)].append(pdf_path)

    source_sets: list[SourceSet] = []
    for key, members in sorted(grouped.items(), key=lambda item: item[0]):
        source_sets.append(
            build_source_set(
                source_label=f"{top_dir.relative_to(source_root)}::{key}",
                pdf_paths=sorted(members, key=lambda item: item.name),
                fallback_name=key or top_dir.name,
            )
        )

    source_sets = _apply_fuzzy_pairing(source_sets)
    return sorted(source_sets, key=lambda item: item.book_name)


def _apply_fuzzy_pairing(source_sets: list[SourceSet]) -> list[SourceSet]:
    paired: list[SourceSet] = []
    pending = source_sets[:]
    changed = True
    while changed:
        changed = False
        question_only = [item for item in pending if item.question_paths and not item.answer_paths and not item.unknown_paths]
        answer_only = [item for item in pending if item.answer_paths and not item.question_paths and not item.unknown_paths]
        for answer_set in answer_only:
            best_match: SourceSet | None = None
            best_score = 0.0
            for question_set in question_only:
                if question_set is answer_set:
                    continue
                score = SequenceMatcher(None, answer_set.book_name, question_set.book_name).ratio()
                if score > best_score:
                    best_match = question_set
                    best_score = score
            if best_match is None or best_score < 0.88:
                continue
            merged = build_source_set(
                source_label=f"{best_match.source_label} + {answer_set.source_label}",
                pdf_paths=best_match.pdf_paths + answer_set.pdf_paths,
                fallback_name=best_match.book_name,
                extra_warnings=[f"Fuzzy paired flat files with score {best_score:.2f}."],
            )
            pending.remove(best_match)
            pending.remove(answer_set)
            pending.append(merged)
            changed = True
            break
    paired.extend(pending)
    return paired


def build_source_set(
    *,
    source_label: str,
    pdf_paths: list[Path],
    fallback_name: str,
    extra_warnings: list[str] | None = None,
) -> SourceSet:
    unique_paths: list[Path] = []
    warnings = list(extra_warnings or [])
    dedupe_groups: dict[str, list[Path]] = defaultdict(list)
    for pdf_path in pdf_paths:
        dedupe_groups[normalize_duplicate_key(pdf_path.stem)].append(pdf_path)

    for key, group in sorted(dedupe_groups.items(), key=lambda item: item[0]):
        chosen = choose_preferred_pdf(group)
        unique_paths.append(chosen)
        if len(group) > 1:
            warnings.append(f"Deduplicated {len(group)} copies for {key}.")

    question_paths: list[Path] = []
    answer_paths: list[Path] = []
    unknown_paths: list[Path] = []
    for pdf_path in sorted(unique_paths, key=lambda item: item.name):
        role = classify_pdf(pdf_path.name)
        if role == "question":
            question_paths.append(pdf_path)
        elif role == "answer":
            answer_paths.append(pdf_path)
        else:
            unknown_paths.append(pdf_path)

    if unknown_paths and not question_paths and answer_paths and len(unknown_paths) == 1:
        question_paths.append(unknown_paths.pop())
        warnings.append("Promoted the only unmarked PDF to question-side because answer-side PDF was explicit.")
    elif unknown_paths and question_paths and not answer_paths and len(unknown_paths) == 1:
        answer_paths.append(unknown_paths.pop())
        warnings.append("Promoted the only unmarked PDF to answer-side because question-side PDF was explicit.")

    if unknown_paths:
        warnings.append(f"{len(unknown_paths)} PDFs could not be classified and were skipped.")
    if not question_paths:
        warnings.append("No question-side PDF was found.")
    if not answer_paths:
        warnings.append("No answer-side PDF was found.")

    book_name = derive_book_name(question_paths, answer_paths, fallback_name)
    return SourceSet(
        source_label=source_label,
        pdf_paths=sorted(unique_paths, key=lambda item: item.name),
        question_paths=sort_role_paths(question_paths, "question"),
        answer_paths=sort_role_paths(answer_paths, "answer"),
        unknown_paths=sorted(unknown_paths, key=lambda item: item.name),
        book_name=book_name,
        warnings=warnings,
    )


def build_plan(source_sets: list[SourceSet], output_root: Path) -> dict[str, object]:
    books: list[dict[str, object]] = []
    warnings: list[str] = []
    book_names: dict[str, int] = defaultdict(int)

    for source_set in source_sets:
        if not source_set.question_paths or not source_set.answer_paths:
            warnings.append(f"Skipped {source_set.source_label}: missing question or answer PDF.")
            continue

        book_name = uniquify_name(source_set.book_name, book_names)
        books.append(
            {
                "book_name": book_name,
                "source_label": source_set.source_label,
                "question_inputs": [str(path) for path in source_set.question_paths],
                "answer_inputs": [str(path) for path in source_set.answer_paths],
                "question_output": str(output_root / book_name / f"{book_name}_习题.pdf"),
                "answer_output": str(output_root / book_name / f"{book_name}_答案.pdf"),
                "warnings": source_set.warnings,
            }
        )
        for warning in source_set.warnings:
            warnings.append(f"{source_set.source_label}: {warning}")

    return {
        "book_count": len(books),
        "warnings": warnings,
        "books": books,
    }


def materialize_plan(plan: dict[str, object], output_root: Path) -> None:
    books = plan["books"]
    assert isinstance(books, list)
    for book in books:
        assert isinstance(book, dict)
        book_name = str(book["book_name"])
        output_dir = output_root / book_name
        if output_dir.exists():
            raise FileExistsError(f"Target directory already exists: {output_dir}")
        output_dir.mkdir(parents=True, exist_ok=False)
        question_inputs = [Path(path) for path in book["question_inputs"]]
        answer_inputs = [Path(path) for path in book["answer_inputs"]]
        merge_or_copy(question_inputs, output_dir / f"{book_name}_习题.pdf")
        merge_or_copy(answer_inputs, output_dir / f"{book_name}_答案.pdf")


def move_to_backup(source_container: Path, backup_root: Path) -> Path:
    backup_root.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    target = backup_root / f"{source_container.name}_{timestamp}"
    counter = 1
    while target.exists():
        counter += 1
        target = backup_root / f"{source_container.name}_{timestamp}_{counter}"
    shutil.move(str(source_container), str(target))
    return target


def merge_or_copy(input_paths: list[Path], output_path: Path) -> None:
    if not input_paths:
        raise ValueError(f"No input PDFs were provided for {output_path}")
    if len(input_paths) == 1:
        shutil.copy2(input_paths[0], output_path)
        return

    document = fitz.open()
    try:
        for input_path in input_paths:
            source = fitz.open(input_path)
            try:
                document.insert_pdf(source)
            finally:
                source.close()
        document.save(output_path)
    finally:
        document.close()


def choose_preferred_pdf(paths: list[Path]) -> Path:
    return sorted(
        paths,
        key=lambda path: (
            _has_copy_suffix(path.stem),
            -path.stat().st_size,
            path.name.lower(),
        ),
    )[0]


def sort_role_paths(paths: list[Path], role: str) -> list[Path]:
    if role == "question":
        return sorted(paths, key=lambda path: ("听力试题" in path.stem, path.name.lower()))
    return sorted(paths, key=lambda path: path.name.lower())


def derive_book_name(question_paths: list[Path], answer_paths: list[Path], fallback_name: str) -> str:
    candidates = [*question_paths, *answer_paths]
    for path in candidates:
        cleaned = clean_display_name(path.stem)
        if cleaned:
            return cleaned
    fallback = clean_display_name(fallback_name)
    if fallback:
        return fallback
    return "未命名试卷"


def classify_pdf(name: str) -> str:
    if any(token in name for token in QUESTION_FIRST_TOKENS):
        return "question"
    has_question = any(token in name for token in QUESTION_TOKENS)
    has_answer = any(token in name for token in ANSWER_TOKENS)
    if has_question and not has_answer:
        return "question"
    if has_answer and not has_question:
        return "answer"
    if has_question:
        return "question"
    if "答案" in name:
        return "answer"
    return "unknown"


def normalize_pair_key(raw_name: str) -> str:
    cleaned = clean_display_name(raw_name)
    cleaned = cleaned.replace("解析", "")
    cleaned = SPACE_RE.sub("", cleaned)
    return cleaned


def clean_display_name(raw_name: str) -> str:
    candidate = COPY_SUFFIX_RE.sub("", raw_name.strip())
    candidate = LEADING_NOISE_RE.sub("", candidate)
    for pattern in TRAILING_ROLE_PATTERNS:
        candidate = pattern.sub("", candidate)
    candidate = candidate.strip(" -_")
    candidate = INVALID_PATH_CHARS_RE.sub("_", candidate)
    candidate = SPACE_RE.sub(" ", candidate).strip().strip(".")
    return candidate


def normalize_duplicate_key(raw_name: str) -> str:
    return SPACE_RE.sub("", COPY_SUFFIX_RE.sub("", raw_name.strip()))


def uniquify_name(book_name: str, seen: dict[str, int]) -> str:
    base = book_name
    seen[base] += 1
    if seen[base] == 1:
        return base
    return f"{base}_{seen[base]}"


def _has_copy_suffix(raw_name: str) -> bool:
    return COPY_SUFFIX_RE.search(raw_name) is not None


def _pdf_children(path: Path) -> list[Path]:
    return [item for item in path.iterdir() if item.is_file() and item.suffix.lower() == ".pdf"]


def render_summary(plan: dict[str, object]) -> str:
    lines = [
        f"Planned books: {plan['book_count']}",
        f"Warnings: {len(plan['warnings'])}",
    ]
    books = plan["books"]
    assert isinstance(books, list)
    for book in books[:10]:
        assert isinstance(book, dict)
        lines.append(
            f"- {book['book_name']}: {book['source_label']} "
            f"(Q={len(book['question_inputs'])}, A={len(book['answer_inputs'])})"
        )
    if len(books) > 10:
        lines.append(f"... and {len(books) - 10} more")
    warnings = plan["warnings"]
    assert isinstance(warnings, list)
    if warnings:
        lines.append("")
        lines.append("Warning samples:")
        for warning in warnings[:10]:
            lines.append(f"- {warning}")
        if len(warnings) > 10:
            lines.append(f"... and {len(warnings) - 10} more")
    return "\n".join(lines)


if __name__ == "__main__":
    main()
