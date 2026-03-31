from __future__ import annotations

import argparse
import json
from pathlib import Path

from _bootstrap import bootstrap

bootstrap()

from stage4.service import run_stage4


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run stage4 matching from a completed 03_transcription directory.")
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--provider-profile", type=str, default=None)
    parser.add_argument("--model", type=str, default="gpt-5.4")
    parser.add_argument("--reasoning-effort", type=str, default="high")
    parser.add_argument("--resume", action=argparse.BooleanOptionalAction, default=True)
    return parser.parse_args()


def main() -> None:
    args = _parse_args()
    summary = run_stage4(
        output_dir=args.output_dir,
        provider_profile=args.provider_profile,
        model=args.model,
        reasoning_effort=args.reasoning_effort,
        resume=args.resume,
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
