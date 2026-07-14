from __future__ import annotations

import os
import shutil
import tempfile
import uuid
from pathlib import Path
from typing import Any

from .augmentation import generate_candidates
from .io import read_jsonl_with_digest, write_json, write_jsonl
from .quality import evaluate_candidate, public_row
from .reporting import profile_data, write_profile, write_report
from .slots import parse_record
from .templates import build_template_library
from .values import build_value_pools


OUTPUT_FILES = (
    "data_profile.md",
    "normalized_queries.jsonl",
    "template_library.jsonl",
    "slot_value_pools.json",
    "synthetic_high_confidence.jsonl",
    "synthetic_need_review.jsonl",
    "synthetic_rejected.jsonl",
    "augmentation_report.md",
    "run_summary.json",
)


def _fsync_directory(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _recover_interrupted_publish(output_dir: Path) -> None:
    parent = output_dir.parent
    parent.mkdir(parents=True, exist_ok=True)
    backups = list(parent.glob(f".{output_dir.name}.backup-*"))
    if not backups:
        return
    newest = max(backups, key=lambda path: path.stat().st_mtime_ns)
    if not output_dir.exists():
        newest.replace(output_dir)
        _fsync_directory(parent)
    for backup in backups:
        if backup.exists():
            shutil.rmtree(backup, ignore_errors=True)


def _publish_directory(staging: Path, output_dir: Path) -> None:
    parent = output_dir.parent
    backup = parent / f".{output_dir.name}.backup-{uuid.uuid4().hex}"
    had_existing = output_dir.exists()
    try:
        for path in staging.iterdir():
            with path.open("rb") as handle:
                os.fsync(handle.fileno())
        _fsync_directory(staging)
        if had_existing:
            if not output_dir.is_dir():
                raise ValueError(f"输出路径不是目录：{output_dir}")
            output_dir.replace(backup)
        staging.replace(output_dir)
        if had_existing:
            shutil.rmtree(backup)
        _fsync_directory(parent)
    except Exception:
        if output_dir.exists() and not had_existing:
            shutil.rmtree(output_dir, ignore_errors=True)
        if backup.exists():
            if output_dir.exists():
                shutil.rmtree(output_dir, ignore_errors=True)
            backup.replace(output_dir)
        raise


def _stage_outputs(
    output_dir: Path,
    profile: dict[str, Any],
    normalized: list[dict[str, Any]],
    templates: list[dict[str, Any]],
    pools: dict[str, Any],
    evaluated: list[dict[str, Any]],
    high: list[dict[str, Any]],
    review: list[dict[str, Any]],
    rejected: list[dict[str, Any]],
    summary: dict[str, Any],
) -> None:
    output_dir.parent.mkdir(parents=True, exist_ok=True)
    _recover_interrupted_publish(output_dir)
    staging = Path(tempfile.mkdtemp(prefix=f".{output_dir.name}.stage-", dir=output_dir.parent))
    try:
        public_templates = [{key: value for key, value in template.items() if not key.startswith("_")} for template in templates]
        public_pools = {key: value for key, value in pools.items() if not key.startswith("_")}
        write_profile(staging / "data_profile.md", profile)
        write_jsonl(staging / "normalized_queries.jsonl", normalized)
        write_jsonl(staging / "template_library.jsonl", public_templates)
        write_json(staging / "slot_value_pools.json", public_pools)
        write_jsonl(staging / "synthetic_high_confidence.jsonl", high)
        write_jsonl(staging / "synthetic_need_review.jsonl", review)
        write_jsonl(staging / "synthetic_rejected.jsonl", rejected)
        write_report(staging / "augmentation_report.md", profile, public_templates, pools, evaluated, high, review, rejected)
        deterministic_summary = {
            key: value for key, value in summary.items() if key not in {"input", "outputs", "input_sha256"}
        }
        deterministic_summary["input_file"] = Path(summary["input"]).name
        deterministic_summary["input_sha256"] = summary["input_sha256"]
        write_json(staging / "run_summary.json", deterministic_summary)
        actual = {path.name for path in staging.iterdir()}
        if actual != set(OUTPUT_FILES):
            raise RuntimeError(f"输出文件集合不完整：{sorted(actual)}")
        _publish_directory(staging, output_dir)
    finally:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)


def run_pipeline(input_path: Path, output_dir: Path, seed: int) -> dict[str, Any]:
    input_path = Path(input_path).expanduser().resolve()
    output_dir = Path(output_dir).expanduser().resolve()
    rows, input_sha256 = read_jsonl_with_digest(input_path)
    parsed = [parse_record(row, index) for index, row in enumerate(rows, 1)]
    normalized = [
        {
            "query_id": record["source_query_id"],
            "raw_query": record["source_query"],
            "normalized_query": record["normalized_query"],
            "task_action": record["task_action"],
            "target_entity": record["target_entity"],
            "conditions": record["conditions"],
            "exclusions": record["exclusions"],
            "market_scopes": record["market_scopes"],
            "requested_output_fields": record["requested_output_fields"],
            "default_output_fields": record["default_output_fields"],
            "result_metrics": record["result_metrics"],
            "output_field_source": record["output_field_source"],
            "output_format": record["output_format"],
            "unique_dates": record["unique_dates"],
            "normalization_actions": record["normalization_actions"],
            "normalization_status": record["normalization_status"],
            "review_reasons": record["review_reasons"],
            "unparsed_text": record["unparsed_text"],
        }
        for record in parsed
    ]
    pools = build_value_pools(parsed)
    templates = build_template_library(parsed)
    profile = profile_data(rows, parsed, seed)
    candidates = generate_candidates(parsed, templates, pools, seed)

    evaluated: list[dict[str, Any]] = []
    seen: set[str] = set()
    for sequence, candidate in enumerate(candidates, 1):
        result = evaluate_candidate(candidate, seen)
        seen.add(result["synthetic_query"])
        result["synthetic_id"] = f"S{sequence:07d}"
        evaluated.append(result)

    high_internal = [
        row for row in evaluated
        if row["is_valid"] and row["risk_level"] == "low" and not row["need_human_review"]
    ]
    review_internal = [
        row for row in evaluated
        if row["is_valid"] and row["risk_level"] in {"medium", "high"} and row["need_human_review"]
    ]
    rejected_internal = [row for row in evaluated if not row["is_valid"]]
    high = [public_row(row, row["synthetic_id"]) for row in high_internal]
    review = [public_row(row, row["synthetic_id"]) for row in review_internal]
    rejected = [public_row(row, row["synthetic_id"]) for row in rejected_internal]
    summary = {
        "input": str(input_path),
        "input_sha256": input_sha256,
        "seed": seed,
        "raw_samples": len(rows),
        "normalization_passed": sum(row["normalization_status"] == "通过" for row in normalized),
        "normalization_need_review": sum(row["normalization_status"] == "待审核" for row in normalized),
        "normalization_rejected": sum(row["normalization_status"] == "拒绝" for row in normalized),
        "templates": len(templates),
        "candidates": len(candidates),
        "high_confidence": len(high),
        "need_review": len(review),
        "rejected": len(rejected),
        "outputs": str(output_dir),
    }
    _stage_outputs(output_dir, profile, normalized, templates, pools, evaluated, high, review, rejected, summary)
    return summary
