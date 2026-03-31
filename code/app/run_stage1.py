from __future__ import annotations

import argparse
import json
from pathlib import Path

from _bootstrap import bootstrap

bootstrap()

from stage1.service import process_source_root


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run stage1 page preprocessing.")
    parser.add_argument("--source-root", type=Path, default=Path("source_file"))
    parser.add_argument("--workspace-root", type=Path, default=Path("workspace"))
    parser.add_argument("--provider-profile", type=str, default=None)
    parser.add_argument("--model", type=str, default="gpt-5.4")
    parser.add_argument("--dpi", type=int, default=200)
    parser.add_argument("--max-page-long-edge-px", type=int, default=2600)
    parser.add_argument("--prefix-limit", type=int, default=12)
    parser.add_argument("--suffix-limit", type=int, default=12)
    parser.add_argument("--reasoning-effort", type=str, default="high")
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--move-catalogue-pages", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--strip-pages", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--resume", action=argparse.BooleanOptionalAction, default=True)
    return parser.parse_args()


def main() -> None:
    args = _parse_args()
    summary = process_source_root(
        args.source_root,
        workspace_root=args.workspace_root,
        provider_profile=args.provider_profile,
        model=args.model,
        dpi=args.dpi,
        max_page_long_edge_px=args.max_page_long_edge_px,
        prefix_limit=args.prefix_limit,
        suffix_limit=args.suffix_limit,
        reasoning_effort=args.reasoning_effort,
        workers=args.workers,
        move_catalogue_pages=args.move_catalogue_pages,
        strip_pages=args.strip_pages,
        resume=args.resume,
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
