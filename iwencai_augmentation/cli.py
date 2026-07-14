from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Sequence

from .config import DEFAULT_SEED
from .io import InputValidationError
from .pipeline import run_pipeline
from .semantic_offline import (
    BatchValidationError,
    build_templates_stage,
    finalize_run,
    prepare_run,
    validate_semantics_stage,
)


SEMANTIC_COMMANDS = {"prepare", "validate-semantics", "build-templates", "finalize"}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="从真实问财 query 构建可追溯的受控数据增强集。",
    )
    parser.add_argument("--input", type=Path, required=True, help="输入 JSONL 文件")
    parser.add_argument("--output-dir", type=Path, default=Path.cwd() / "outputs", help="输出目录")
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED, help="确定性随机种子")
    return parser


def build_semantic_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="构建执行语义 AST 与高可读金融用户问题模板。",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    prepare = subparsers.add_parser("prepare", help="校验输入并创建离线语义标注批次")
    prepare.add_argument("--input", type=Path, required=True, help="输入 JSONL 文件")
    prepare.add_argument("--run-dir", type=Path, required=True, help="本地批处理工作目录")
    prepare.add_argument("--batch-size", type=int, default=50, help="每批问题数")
    prepare.add_argument("--limit", type=int, help="只处理前 N 条，用于校准运行")
    prepare.add_argument("--sample-size", type=int, help="按任务、长度和多轮状态分层抽取 N 条")
    prepare.add_argument("--overwrite", action="store_true", help="覆盖工作目录中的本流程文件")

    validate = subparsers.add_parser("validate-semantics", help="合并并校验 Codex 语义批次")
    validate.add_argument("--run-dir", type=Path, required=True, help="本地批处理工作目录")

    templates = subparsers.add_parser("build-templates", help="按 AST 拓扑归并模板并创建生成批次")
    templates.add_argument("--run-dir", type=Path, required=True, help="本地批处理工作目录")
    templates.add_argument("--batch-size", type=int, default=50, help="每个生成批次的记录数")

    finalize = subparsers.add_parser("finalize", help="复核生成问句并发布 JSONL 与审核工作簿")
    finalize.add_argument("--run-dir", type=Path, required=True, help="本地批处理工作目录")
    finalize.add_argument("--output-dir", type=Path, required=True, help="最终 semantic-v1 输出目录")
    finalize.add_argument("--no-workbook", action="store_true", help="跳过 Excel，仅用于测试环境")
    return parser


def _run_semantic(argv: Sequence[str]) -> int:
    parser = build_semantic_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "prepare":
            summary = prepare_run(
                args.input,
                args.run_dir,
                args.batch_size,
                overwrite=args.overwrite,
                limit=args.limit,
                sample_size=args.sample_size,
            )
        elif args.command == "validate-semantics":
            summary = validate_semantics_stage(args.run_dir)
        elif args.command == "build-templates":
            summary = build_templates_stage(args.run_dir, args.batch_size)
        else:
            summary = finalize_run(args.run_dir, args.output_dir, build_workbook=not args.no_workbook)
    except (BatchValidationError, InputValidationError, OSError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    arguments = list(argv) if argv is not None else sys.argv[1:]
    if arguments and arguments[0] in SEMANTIC_COMMANDS:
        return _run_semantic(arguments)
    parser = build_parser()
    args = parser.parse_args(arguments)
    try:
        summary = run_pipeline(args.input, args.output_dir, args.seed)
    except (InputValidationError, OSError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0
