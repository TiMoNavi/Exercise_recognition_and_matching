from __future__ import annotations

import argparse

import uvicorn

from _bootstrap import bootstrap

bootstrap()


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run the local pipeline monitoring UI.")
    parser.add_argument("--host", type=str, default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    return parser.parse_args()


def main() -> None:
    args = _parse_args()
    uvicorn.run("pipeline.web:app", host=args.host, port=args.port, reload=False)


if __name__ == "__main__":
    main()
