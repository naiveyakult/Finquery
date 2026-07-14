from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from .io import read_jsonl_with_digest, write_json, write_jsonl
from .semantic import PROMPT_VERSION, SCHEMA_VERSION, build_semantic_record, validate_semantic_record
from .semantic_templates import build_semantic_templates, generated_query_rows, validate_generated_variant


class BatchValidationError(ValueError):
    """Raised when offline annotation batches are incomplete or inconsistent."""


MANAGED_PATHS = (
    "source_batches",
    "semantic_batches",
    "validated",
    "templates",
    "generation_batches",
    "prompts",
    "run_manifest.json",
)


def _read_plain_jsonl(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for line_number, raw_line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not raw_line.strip():
            continue
        try:
            value = json.loads(raw_line)
        except json.JSONDecodeError as exc:
            raise BatchValidationError(f"invalid_json:{path.name}:{line_number}:{exc.msg}") from exc
        if not isinstance(value, dict):
            raise BatchValidationError(f"invalid_record:{path.name}:{line_number}")
        rows.append(value)
    return rows


def _batch_rows(rows: list[dict[str, Any]], batch_size: int) -> list[list[dict[str, Any]]]:
    return [rows[index:index + batch_size] for index in range(0, len(rows), batch_size)]


def _rough_operation(query: str) -> str:
    if "回测" in query:
        return "backtest"
    if re.search(r"买入|卖出|止盈|止损|建仓|清仓", query):
        return "strategy"
    if re.search(r"排名|排序|前\d+|最高|最低", query):
        return "rank"
    if re.search(r"统计|计算|平均|总和", query):
        return "aggregate"
    if re.search(r"比较|对比|分别", query):
        return "compare"
    return "filter"


def _stratified_sample(rows: list[dict[str, Any]], sample_size: int) -> list[dict[str, Any]]:
    if sample_size <= 0:
        raise ValueError("sample_size must be positive")
    if sample_size >= len(rows):
        return rows
    buckets: dict[tuple[str, str, bool], list[tuple[int, dict[str, Any]]]] = {}
    for index, row in enumerate(rows):
        length = len(row["q"])
        length_bucket = "short" if length <= 40 else "medium" if length <= 100 else "long"
        key = (_rough_operation(row["q"]), length_bucket, bool(row["m"]))
        buckets.setdefault(key, []).append((index, row))
    selected: list[tuple[int, dict[str, Any]]] = []
    positions = {key: 0 for key in buckets}
    keys = sorted(buckets)
    while len(selected) < sample_size:
        progressed = False
        for key in keys:
            position = positions[key]
            if position >= len(buckets[key]):
                continue
            selected.append(buckets[key][position])
            positions[key] += 1
            progressed = True
            if len(selected) == sample_size:
                break
        if not progressed:
            break
    return [row for _, row in sorted(selected)]


def _clear_managed(run_dir: Path) -> None:
    for name in MANAGED_PATHS:
        path = run_dir / name
        if path.is_dir():
            shutil.rmtree(path)
        elif path.exists():
            path.unlink()


def _prompt_source_dir() -> Path:
    return Path(__file__).resolve().parent.parent / "prompts"


def prepare_run(
    input_path: Path,
    run_dir: Path,
    batch_size: int = 50,
    *,
    overwrite: bool = False,
    limit: int | None = None,
    sample_size: int | None = None,
) -> dict[str, Any]:
    input_path = Path(input_path).expanduser().resolve()
    run_dir = Path(run_dir).expanduser().resolve()
    if batch_size <= 0:
        raise ValueError("batch_size must be positive")
    if run_dir.exists() and any(run_dir.iterdir()):
        if not overwrite:
            raise FileExistsError(f"run directory is not empty: {run_dir}")
        _clear_managed(run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)
    rows, input_sha256 = read_jsonl_with_digest(input_path)
    if limit is not None and sample_size is not None:
        raise ValueError("limit and sample_size cannot be used together")
    sample_strategy = "all"
    if sample_size is not None:
        rows = _stratified_sample(rows, sample_size)
        sample_strategy = "operation_length_multiturn_round_robin"
    elif limit is not None:
        rows = rows[:limit]
        sample_strategy = "head_limit"
    source_records = [
        {
            "query_id": str(row.get("case_id") or row.get("trace_id") or f"Q{index:06d}"),
            "source_index": index,
            "raw_query": row["q"],
            "category_id": str(row["c"]),
            "category_name": row["n"],
            "reason": row["r"],
            "is_multi_turn": row["m"],
        }
        for index, row in enumerate(rows, 1)
    ]
    source_dir = run_dir / "source_batches"
    semantic_dir = run_dir / "semantic_batches"
    prompt_dir = run_dir / "prompts"
    source_dir.mkdir()
    semantic_dir.mkdir()
    prompt_dir.mkdir()
    batches = _batch_rows(source_records, batch_size)
    for index, batch in enumerate(batches, 1):
        name = f"batch_{index:04d}.jsonl"
        write_jsonl(source_dir / name, batch)
        drafts = [build_semantic_record(row["raw_query"], row["query_id"]) for row in batch]
        write_jsonl(semantic_dir / name, drafts)
    for prompt in _prompt_source_dir().glob("*.md"):
        shutil.copy2(prompt, prompt_dir / prompt.name)
    manifest = {
        "schema_version": SCHEMA_VERSION,
        "prompt_version": PROMPT_VERSION,
        "input_file": input_path.name,
        "input_sha256": input_sha256,
        "source_records": len(source_records),
        "batch_size": batch_size,
        "batch_count": len(batches),
        "sample_strategy": sample_strategy,
        "stage": "prepared",
    }
    write_json(run_dir / "run_manifest.json", manifest)
    return manifest


def _load_expected_ids(run_dir: Path) -> list[str]:
    source_files = sorted((run_dir / "source_batches").glob("batch_*.jsonl"))
    if not source_files:
        raise BatchValidationError("missing_source_batches")
    return [row["query_id"] for path in source_files for row in _read_plain_jsonl(path)]


def _load_batch_records(directory: Path) -> list[dict[str, Any]]:
    files = sorted(directory.glob("batch_*.jsonl"))
    if not files:
        raise BatchValidationError(f"missing_batches:{directory.name}")
    return [row for path in files for row in _read_plain_jsonl(path)]


def _validate_identity(expected_ids: list[str], records: list[dict[str, Any]]) -> None:
    actual_ids = [str(row.get("query_id", "")) for row in records]
    duplicates = sorted({value for value in actual_ids if actual_ids.count(value) > 1})
    if duplicates:
        raise BatchValidationError("duplicate_query_ids:" + ",".join(duplicates[:10]))
    missing = sorted(set(expected_ids) - set(actual_ids))
    if missing:
        raise BatchValidationError("missing_query_ids:" + ",".join(missing[:10]))
    extra = sorted(set(actual_ids) - set(expected_ids))
    if extra:
        raise BatchValidationError("unexpected_query_ids:" + ",".join(extra[:10]))


def validate_semantics_stage(run_dir: Path) -> dict[str, Any]:
    run_dir = Path(run_dir).expanduser().resolve()
    expected_ids = _load_expected_ids(run_dir)
    records = _load_batch_records(run_dir / "semantic_batches")
    _validate_identity(expected_ids, records)
    by_id = {row["query_id"]: row for row in records}
    ordered: list[dict[str, Any]] = []
    for query_id in expected_ids:
        record = by_id[query_id]
        errors = validate_semantic_record(record)
        record["validation_errors"] = errors
        if errors and record.get("validation_status") == "passed":
            record["validation_status"] = "pending_review"
        ordered.append(record)
    validated_dir = run_dir / "validated"
    validated_dir.mkdir(exist_ok=True)
    review = [
        row for row in ordered
        if row.get("validation_status") != "passed"
        or row.get("validation_errors")
        or row.get("review_pass_1") != "accepted"
        or row.get("review_pass_2") != "accepted"
    ]
    write_jsonl(validated_dir / "semantic_records.jsonl", ordered)
    write_jsonl(validated_dir / "semantic_review.jsonl", review)
    manifest = json.loads((run_dir / "run_manifest.json").read_text(encoding="utf-8"))
    manifest.update({
        "stage": "semantics_validated",
        "semantic_passed": sum(row.get("validation_status") == "passed" for row in ordered),
        "semantic_pending_review": sum(row.get("validation_status") == "pending_review" for row in ordered),
        "semantic_rejected": sum(row.get("validation_status") == "rejected" for row in ordered),
        "semantic_review_records": len(review),
    })
    write_json(run_dir / "run_manifest.json", manifest)
    return manifest


def build_templates_stage(run_dir: Path, batch_size: int = 50) -> dict[str, Any]:
    run_dir = Path(run_dir).expanduser().resolve()
    records_path = run_dir / "validated" / "semantic_records.jsonl"
    if not records_path.exists():
        raise BatchValidationError("missing_validated_semantics")
    records = _read_plain_jsonl(records_path)
    templates = build_semantic_templates(records)
    generated = generated_query_rows(templates)
    template_dir = run_dir / "templates"
    generation_dir = run_dir / "generation_batches"
    template_dir.mkdir(exist_ok=True)
    if generation_dir.exists():
        shutil.rmtree(generation_dir)
    generation_dir.mkdir()
    write_jsonl(template_dir / "template_library.jsonl", templates)
    for index, batch in enumerate(_batch_rows(generated, batch_size), 1):
        write_jsonl(generation_dir / f"batch_{index:04d}.jsonl", batch)
    manifest = json.loads((run_dir / "run_manifest.json").read_text(encoding="utf-8"))
    manifest.update({
        "stage": "templates_built",
        "templates": len(templates),
        "generation_records": len(generated),
        "generation_batch_count": len(_batch_rows(generated, batch_size)),
    })
    write_json(run_dir / "run_manifest.json", manifest)
    return manifest


def _public_template(template: dict[str, Any]) -> dict[str, Any]:
    return copy_without(template, {"representative_semantics"})


def copy_without(value: dict[str, Any], excluded: set[str]) -> dict[str, Any]:
    return {key: item for key, item in value.items() if key not in excluded}


def _publish(staging: Path, output_dir: Path) -> None:
    backup = output_dir.with_name(output_dir.name + ".backup")
    if backup.exists():
        shutil.rmtree(backup)
    if output_dir.exists():
        output_dir.replace(backup)
    try:
        staging.replace(output_dir)
    except Exception:
        if backup.exists() and not output_dir.exists():
            backup.replace(output_dir)
        raise
    if backup.exists():
        shutil.rmtree(backup)


def finalize_run(run_dir: Path, output_dir: Path, *, build_workbook: bool = True) -> dict[str, Any]:
    run_dir = Path(run_dir).expanduser().resolve()
    output_dir = Path(output_dir).expanduser().resolve()
    records = _read_plain_jsonl(run_dir / "validated" / "semantic_records.jsonl")
    review = _read_plain_jsonl(run_dir / "validated" / "semantic_review.jsonl")
    templates = _read_plain_jsonl(run_dir / "templates" / "template_library.jsonl")
    generated = _load_batch_records(run_dir / "generation_batches")
    template_by_id = {template["template_id"]: template for template in templates}
    generated_ids: set[str] = set()
    for row in generated:
        generated_id = row["generated_id"]
        if generated_id in generated_ids:
            raise BatchValidationError("duplicate_generated_ids:" + generated_id)
        generated_ids.add(generated_id)
        template = template_by_id.get(row["template_id"])
        if template is None:
            raise BatchValidationError("unknown_template_id:" + row["template_id"])
        validation = validate_generated_variant(template, row["style"], row["generated_query"])
        row["equivalent"] = validation["equivalent"]
        row["semantic_differences"] = validation["differences"]
        row["validation_errors"] = validation["validation_errors"]
        row["generated_semantics"] = validation["generated_semantics"]
        row["review_status"] = "pending" if row["equivalent"] else "needs_review"

    source_manifest = json.loads((run_dir / "run_manifest.json").read_text(encoding="utf-8"))
    manifest = {
        "schema_version": source_manifest["schema_version"],
        "prompt_version": source_manifest["prompt_version"],
        "input_file": source_manifest["input_file"],
        "input_sha256": source_manifest["input_sha256"],
        "source_records": len(records),
        "semantic_passed": sum(row.get("validation_status") == "passed" for row in records),
        "semantic_pending_review": sum(row.get("validation_status") == "pending_review" for row in records),
        "semantic_rejected": sum(row.get("validation_status") == "rejected" for row in records),
        "semantic_review_records": len(review),
        "templates": len(templates),
        "templates_approved": sum(row.get("review_status") == "approved" for row in templates),
        "generated_queries": len(generated),
        "generated_equivalent": sum(bool(row["equivalent"]) for row in generated),
        "generated_needs_review": sum(not row["equivalent"] for row in generated),
    }
    output_dir.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=f".{output_dir.name}.stage-", dir=output_dir.parent))
    try:
        write_jsonl(staging / "semantic_records.jsonl", records)
        write_jsonl(staging / "semantic_review.jsonl", review)
        write_jsonl(staging / "template_library.jsonl", [_public_template(row) for row in templates])
        write_jsonl(staging / "generated_queries.jsonl", generated)
        write_json(staging / "run_manifest.json", manifest)
        if build_workbook:
            script = Path(__file__).resolve().parent.parent / "scripts" / "build_template_review.mjs"
            subprocess.run(["node", str(script), str(staging)], check=True)
            if not (staging / "template_review.xlsx").exists():
                raise RuntimeError("workbook builder did not create template_review.xlsx")
        _publish(staging, output_dir)
    finally:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
    return manifest
