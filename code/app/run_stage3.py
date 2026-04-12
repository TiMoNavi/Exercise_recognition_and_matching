from __future__ import annotations

import argparse
import json
from pathlib import Path

from _bootstrap import bootstrap

bootstrap()

from stage3.service import process_explicit_inputs


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run stage3 transcription from explicit question/answer/image paths.")
    parser.add_argument("--book-name", type=str, required=True)
    parser.add_argument("--question-dir", type=Path, required=True)
    parser.add_argument("--answer-dir", type=Path, required=True)
    parser.add_argument("--skeleton-md", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--provider-profile", type=str, default=None)
    parser.add_argument("--model", type=str, default="gpt-5.4")
    parser.add_argument("--reasoning-effort", type=str, default="high")
    parser.add_argument("--resume", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--answer-two-pass-mode", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--mode", type=str, choices=["all", "question", "answer", "finalize"], default="all")
    parser.add_argument("--max-question-pages", type=int, default=None)
    parser.add_argument("--max-answer-pages", type=int, default=None)
    return parser.parse_args()


def main() -> None:
    args = _parse_args()
    summary = process_explicit_inputs(
        book_name=args.book_name,
        question_dir=args.question_dir,
        answer_dir=args.answer_dir,
        skeleton_md=args.skeleton_md,
        output_root=args.output_root,
        provider_profile=args.provider_profile,
        model=args.model,
        reasoning_effort=args.reasoning_effort,
        resume=args.resume,
        answer_two_pass_mode=args.answer_two_pass_mode,
        mode=args.mode,
        max_question_pages=args.max_question_pages,
        max_answer_pages=args.max_answer_pages,
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
