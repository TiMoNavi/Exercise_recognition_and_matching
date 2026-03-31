from __future__ import annotations

import argparse
import json
from pathlib import Path

from _bootstrap import bootstrap

bootstrap()

from stage3.performance.report import write_performance_summary


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build a stage3 performance summary from JSONL logs.")
    parser.add_argument("--output-dir", type=Path, required=True, help="Stage3 03_transcription output directory.")
    return parser.parse_args()


def main() -> None:
    args = _parse_args()
    performance_dir = args.output_dir.resolve() / "performance"
    summary = write_performance_summary(performance_dir)
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
