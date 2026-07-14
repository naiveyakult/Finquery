from __future__ import annotations

import json
import hashlib
from pathlib import Path
from typing import Any, Iterable

from .config import CATEGORY_ID, CATEGORY_NAME


class InputValidationError(ValueError):
    """Raised when an input JSONL row violates the category 01 contract."""


def _validate_row(row: Any, line_number: int) -> dict[str, Any]:
    prefix = f"输入文件第 {line_number} 行"
    if not isinstance(row, dict):
        raise InputValidationError(f"{prefix}必须是 JSON 对象")

    query = row.get("q")
    if not isinstance(query, str) or not query.strip():
        raise InputValidationError(f"{prefix}字段 q 必须是非空字符串")
    if str(row.get("c", "")) != CATEGORY_ID or str(row.get("n", "")) != CATEGORY_NAME:
        raise InputValidationError(f"{prefix}类别必须是 {CATEGORY_ID} {CATEGORY_NAME}")

    for field, expected in (("r", str), ("l", int), ("m", bool)):
        if field not in row:
            raise InputValidationError(f"{prefix}缺少必需字段 {field}")
        if not isinstance(row[field], expected) or (expected is int and isinstance(row[field], bool)):
            raise InputValidationError(f"{prefix}字段 {field} 类型不正确")
    return row


def read_jsonl_with_digest(path: Path) -> tuple[list[dict[str, Any]], str]:
    if not path.exists():
        raise InputValidationError(f"输入文件不存在：{path}")
    if not path.is_file():
        raise InputValidationError(f"输入路径不是文件：{path}")

    try:
        raw_bytes = path.read_bytes()
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise InputValidationError(f"输入文件不是有效 UTF-8：{path}") from exc
    rows: list[dict[str, Any]] = []
    for line_number, raw_line in enumerate(text.splitlines(), 1):
        line = raw_line.strip()
        if not line:
            raise InputValidationError(f"输入文件第 {line_number} 行为空")
        try:
            row = json.loads(line)
        except json.JSONDecodeError as exc:
            raise InputValidationError(f"输入文件第 {line_number} 行 JSON 无效：{exc.msg}") from exc
        rows.append(_validate_row(row, line_number))
    if not rows:
        raise InputValidationError(f"输入文件没有数据：{path}")
    return rows, hashlib.sha256(raw_bytes).hexdigest()


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    rows, _ = read_jsonl_with_digest(path)
    return rows


def write_jsonl(path: Path, rows: Iterable[dict[str, Any]]) -> None:
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False, sort_keys=False, separators=(",", ":")) + "\n")


def write_json(path: Path, value: Any) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=False) + "\n", encoding="utf-8")
