from __future__ import annotations

import argparse
import json
from pathlib import Path

from _bootstrap import bootstrap

bootstrap()

from stage0.service import process_source_root


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run stage0 book-level reorganization.")
    parser.add_argument("--input", type=Path, default=Path("source_file"))
    parser.add_argument("--workspace-root", type=Path, default=Path("workspace"))
    parser.add_argument("--provider-profile", type=str, default=None)
    parser.add_argument("--workers", type=int, default=1)
    return parser.parse_args()


def main() -> None:
    args = _parse_args()
    summary = process_source_root(
        args.input,
        workspace_root=args.workspace_root,
        provider_profile=args.provider_profile,
        workers=args.workers,
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
