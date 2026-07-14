from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Sequence

from .config import DEFAULT_SEED
from .io import InputValidationError
from .pipeline import run_pipeline


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="从真实问财 query 构建可追溯的受控数据增强集。",
    )
    parser.add_argument("--input", type=Path, required=True, help="输入 JSONL 文件")
    parser.add_argument("--output-dir", type=Path, default=Path.cwd() / "outputs", help="输出目录")
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED, help="确定性随机种子")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        summary = run_pipeline(args.input, args.output_dir, args.seed)
    except (InputValidationError, OSError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0
