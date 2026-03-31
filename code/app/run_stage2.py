from __future__ import annotations

import argparse
import json
from pathlib import Path

from _bootstrap import bootstrap

bootstrap()

from stage2.service import process_book_root


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run stage2 catalogue extraction for a single book workspace.")
    parser.add_argument("--book-root", type=Path, required=True)
    parser.add_argument("--output-book-root", type=Path, default=None)
    parser.add_argument("--provider-profile", type=str, default=None)
    parser.add_argument("--model", type=str, default="gpt-5.4")
    parser.add_argument("--reasoning-effort", type=str, default="high")
    parser.add_argument("--resume", action=argparse.BooleanOptionalAction, default=True)
    return parser.parse_args()


def main() -> None:
    args = _parse_args()
    summary = process_book_root(
        args.book_root,
        output_book_root=args.output_book_root,
        provider_profile=args.provider_profile,
        model=args.model,
        reasoning_effort=args.reasoning_effort,
        resume=args.resume,
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
