from __future__ import annotations

import copy
import json
import re
from typing import Any, Iterator

from .normalization import normalize_query


SCHEMA_VERSION = "1.0"
PROMPT_VERSION = "semantic-extraction-v1"
COMMUTATIVE_NODES = {"all", "any"}


def _time_kind(value: str) -> str:
    if re.search(r"近|最近|过去|前|交易日|周|月内|年", value) and not re.search(r"月\d{1,2}日", value):
        return "range"
    return "date"


def _strip_with_positions(text: str) -> tuple[str, list[int]]:
    compact: list[str] = []
    positions: list[int] = []
    for index, char in enumerate(text):
        if char.isspace():
            continue
        compact.append(char)
        positions.append(index)
    return "".join(compact), positions


def _locate_evidence(text: str, fragment: str, cursor: int = 0) -> tuple[list[int], int]:
    if not fragment:
        return [0, 0], cursor
    direct = text.find(fragment, cursor)
    if direct >= 0:
        return [direct, direct + len(fragment)], direct + len(fragment)
    compact_text, positions = _strip_with_positions(text)
    compact_fragment = re.sub(r"\s+", "", fragment)
    compact_cursor = sum(1 for position in positions if position < cursor)
    found = compact_text.find(compact_fragment, compact_cursor)
    if found < 0:
        found = compact_text.find(compact_fragment)
    if found < 0 or not positions:
        return [0, 0], cursor
    start = positions[found]
    end_index = found + len(compact_fragment) - 1
    end = positions[end_index] + 1
    return [start, end], end


def _base_predicate(
    predicate_type: str,
    raw_query: str,
    evidence_text: str,
    evidence_span: list[int],
) -> dict[str, Any]:
    exact = raw_query[evidence_span[0]:evidence_span[1]] if evidence_span != [0, 0] else evidence_text
    return {
        "node_type": "predicate",
        "predicate_type": predicate_type,
        "evidence_text": exact,
        "evidence_span": evidence_span,
    }


def _condition_predicate(
    condition: dict[str, Any], raw_query: str, evidence_span: list[int]
) -> dict[str, Any]:
    node = _base_predicate(condition["condition_type"], raw_query, condition["raw_text"], evidence_span)
    date = condition.get("date")
    node["time_scope"] = {"kind": _time_kind(date), "value": date} if date else None
    node["definition_required"] = bool(condition.get("requires_definition"))
    if condition["condition_type"] == "metric_range":
        node.update({
            "predicate_type": "metric_range",
            "lhs": {"expr_type": "metric_ref", "name": condition["metric"]},
            "operator": condition["operator"],
            "range": {
                "lower": condition["lower"],
                "upper": condition["upper"],
                "unit": condition["unit"],
            },
        })
    elif condition["condition_type"] == "metric_threshold":
        node.update({
            "predicate_type": "metric_compare",
            "lhs": {"expr_type": "metric_ref", "name": condition["metric"]},
            "operator": condition["operator"],
            "rhs": {"expr_type": "literal", "value": condition["lower"], "unit": condition["unit"]},
        })
    else:
        node.update({
            "predicate_type": "opaque_predicate",
            "text": condition.get("signal") or condition["raw_text"],
            "definition_required": bool(condition.get("requires_definition")),
        })
    return node


def _exclusion_predicate(exclusion: dict[str, Any], raw_query: str, evidence_span: list[int]) -> dict[str, Any]:
    predicate = _base_predicate("scope_exclusion", raw_query, exclusion["raw_text"], evidence_span)
    predicate.update({
        "scope_type": exclusion["category"],
        "value": exclusion["value"],
        "time_scope": None,
        "definition_required": False,
    })
    return {
        "node_type": "not",
        "child": predicate,
        "evidence_text": predicate["evidence_text"],
        "evidence_span": list(predicate["evidence_span"]),
    }


def _opaque_predicate(raw_query: str, text: str) -> dict[str, Any]:
    compact = re.sub(r"\s+", "", text)
    span, _ = _locate_evidence(raw_query, compact)
    if span == [0, 0] and raw_query:
        span = [0, len(raw_query)]
    evidence = raw_query[span[0]:span[1]] if span != [0, 0] else compact
    return {
        "node_type": "predicate",
        "predicate_type": "opaque_predicate",
        "text": compact,
        "time_scope": None,
        "definition_required": True,
        "evidence_text": evidence,
        "evidence_span": span,
    }


def _boolean_tree(raw_query: str, positioned: list[tuple[list[int], dict[str, Any]]]) -> dict[str, Any]:
    if not positioned:
        return {"node_type": "all", "children": [], "evidence_text": raw_query, "evidence_span": [0, len(raw_query)]}
    positioned.sort(key=lambda item: (item[0][0], item[0][1]))
    groups: list[list[dict[str, Any]]] = [[positioned[0][1]]]
    for previous, current in zip(positioned, positioned[1:]):
        between = raw_query[previous[0][1]:current[0][0]]
        if re.search(r"或者|或", between):
            groups[-1].append(current[1])
        else:
            groups.append([current[1]])
    terms: list[dict[str, Any]] = []
    for group in groups:
        if len(group) == 1:
            terms.append(group[0])
            continue
        start = min(child["evidence_span"][0] for child in group)
        end = max(child["evidence_span"][1] for child in group)
        terms.append({
            "node_type": "any",
            "children": group,
            "evidence_text": raw_query[start:end],
            "evidence_span": [start, end],
        })
    if len(terms) == 1:
        return terms[0]
    start = min(child["evidence_span"][0] for child in terms)
    end = max(child["evidence_span"][1] for child in terms)
    return {
        "node_type": "all",
        "children": terms,
        "evidence_text": raw_query[start:end],
        "evidence_span": [start, end],
    }


def _operation(value: str) -> str:
    return {
        "筛选": "filter",
        "排序": "rank",
        "统计": "aggregate",
        "比较": "compare",
        "回测": "backtest",
        "交易策略": "strategy",
    }.get(value, "other")


def _entity(value: str) -> str:
    return {"股票": "stock", "行业": "industry", "指数": "index"}.get(value, "other")


def _extract_order_limit(raw_query: str) -> tuple[list[dict[str, Any]], int | None]:
    limit_match = re.search(r"(?:前|top\s*)(\d+)", raw_query, re.I)
    direction = None
    if re.search(r"从高到低|从大到小|最高|排名靠前", raw_query):
        direction = "desc"
    elif re.search(r"从低到高|从小到大|最低|倒数", raw_query):
        direction = "asc"
    order_by: list[dict[str, Any]] = []
    if direction:
        metric_match = re.search(r"([A-Za-z]+|[\u4e00-\u9fff]{2,10})(?:从高到低|从大到小|从低到高|从小到大|排名)", raw_query)
        order_by.append({"expression": metric_match.group(1) if metric_match else None, "direction": direction})
    return order_by, int(limit_match.group(1)) if limit_match else None


def _clean_unmapped_fragment(value: str) -> str:
    cleaned = value
    for token in ("按条件", "条件为", "进行排序", "交易策略计算", "策略计算", "给定条件", "帮我", "查询"):
        cleaned = cleaned.replace(token, "")
    cleaned = re.sub(r"取前\d+$", "", cleaned)
    cleaned = cleaned.replace("对进行", "").replace("对执行", "")
    return cleaned.strip("，,。；;：:、？?！!")


def build_semantic_record(raw_query: str, query_id: str) -> dict[str, Any]:
    raw_query = str(raw_query or "")
    normalization = normalize_query(raw_query, query_id)
    positioned: list[tuple[list[int], dict[str, Any]]] = []
    cursor = 0
    ambiguities: list[str] = []
    for condition in normalization["conditions"]:
        span, cursor = _locate_evidence(raw_query, condition["raw_text"], cursor)
        node = _condition_predicate(condition, raw_query, span)
        positioned.append((span, node))
        if node.get("definition_required"):
            ambiguities.append(str(node.get("text") or condition.get("signal") or condition["raw_text"]))
    for exclusion in normalization["exclusions"]:
        span, _ = _locate_evidence(raw_query, exclusion["raw_text"])
        positioned.append((span, _exclusion_predicate(exclusion, raw_query, span)))

    unmapped_fragments: list[str] = []
    if normalization["unparsed_text"]:
        unmapped = _clean_unmapped_fragment(normalization["unparsed_text"])
        if unmapped:
            unmapped_fragments.append(unmapped)
            opaque = _opaque_predicate(raw_query, unmapped)
            positioned.append((opaque["evidence_span"], opaque))

    operation = _operation(normalization["task_action"])
    order_by, limit = _extract_order_limit(raw_query)
    strategy = None
    calculations: list[dict[str, Any]] = []
    if operation in {"backtest", "strategy"}:
        strategy = {"operation": operation, "definition_required": True}
    elif operation in {"aggregate", "compare"}:
        calculations = [{"operation": operation, "definition_required": True}]

    errors = []
    if normalization["normalization_status"] == "拒绝":
        status = "rejected"
    elif ambiguities or unmapped_fragments or operation in {"backtest", "strategy", "aggregate", "compare", "other"}:
        status = "pending_review"
    else:
        status = "passed"

    record = {
        "schema_version": SCHEMA_VERSION,
        "prompt_version": PROMPT_VERSION,
        "query_id": str(query_id),
        "raw_query": raw_query,
        "operation": operation,
        "target": {
            "entity_type": _entity(normalization["target_entity"]),
            "market_scope": list(normalization["market_scopes"]),
        },
        "where": _boolean_tree(raw_query, positioned),
        "projection": list(normalization["requested_output_fields"]),
        "group_by": [],
        "order_by": order_by,
        "limit": limit,
        "calculations": calculations,
        "strategy": strategy,
        "output": {"fields": list(normalization["requested_output_fields"]), "format": normalization["output_format"]},
        "ambiguities": list(dict.fromkeys(ambiguities)),
        "unmapped_fragments": unmapped_fragments,
        "annotation_source": "deterministic_draft",
        "review_pass_1": "not_run",
        "review_pass_2": "not_run",
        "validation_status": status,
        "validation_errors": errors,
    }
    record["validation_errors"] = validate_semantic_record(record)
    if record["validation_errors"] and record["validation_status"] == "passed":
        record["validation_status"] = "pending_review"
    return record


def walk_nodes(node: dict[str, Any]) -> Iterator[dict[str, Any]]:
    yield node
    if node.get("node_type") in {"all", "any"}:
        for child in node.get("children", []):
            yield from walk_nodes(child)
    elif node.get("node_type") == "not" and isinstance(node.get("child"), dict):
        yield from walk_nodes(node["child"])


def validate_semantic_record(record: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    required = {"schema_version", "query_id", "raw_query", "operation", "target", "where", "projection", "output"}
    if not required <= record.keys():
        errors.append("missing_required_fields")
        return errors
    if record["schema_version"] != SCHEMA_VERSION:
        errors.append("unsupported_schema_version")
    if not isinstance(record["where"], dict):
        errors.append("invalid_where")
        return errors
    raw_query = record["raw_query"]
    for node in walk_nodes(record["where"]):
        node_type = node.get("node_type")
        if node_type not in {"all", "any", "not", "predicate"}:
            errors.append("invalid_node_type")
        span = node.get("evidence_span")
        evidence = node.get("evidence_text")
        if not isinstance(span, list) or len(span) != 2 or not all(isinstance(value, int) for value in span):
            errors.append("invalid_evidence_span")
        elif span == [0, 0] and raw_query:
            errors.append("evidence_not_located")
        elif not (0 <= span[0] <= span[1] <= len(raw_query)) or raw_query[span[0]:span[1]] != evidence:
            errors.append("evidence_span_mismatch")
        if node_type == "predicate":
            if node.get("predicate_type") == "metric_range":
                bounds = node.get("range", {})
                if bounds.get("lower") is None or bounds.get("upper") is None:
                    errors.append("missing_range_bound")
                elif bounds["lower"] > bounds["upper"]:
                    errors.append("descending_range")
    return sorted(set(errors))


def _canonical_node(node: dict[str, Any]) -> dict[str, Any]:
    node_type = node["node_type"]
    if node_type in COMMUTATIVE_NODES:
        children = [_canonical_node(child) for child in node.get("children", [])]
        children.sort(key=lambda child: json.dumps(child, ensure_ascii=False, sort_keys=True, separators=(",", ":")))
        return {"node_type": node_type, "children": children}
    if node_type == "not":
        return {"node_type": "not", "child": _canonical_node(node["child"])}
    ignored = {"evidence_text", "evidence_span"}
    return {key: copy.deepcopy(value) for key, value in sorted(node.items()) if key not in ignored}


def canonical_semantics(record: dict[str, Any]) -> dict[str, Any]:
    return {
        "operation": record["operation"],
        "target": copy.deepcopy(record["target"]),
        "where": _canonical_node(record["where"]),
        "projection": copy.deepcopy(record.get("projection", [])),
        "group_by": copy.deepcopy(record.get("group_by", [])),
        "order_by": copy.deepcopy(record.get("order_by", [])),
        "limit": record.get("limit"),
        "calculations": copy.deepcopy(record.get("calculations", [])),
        "strategy": copy.deepcopy(record.get("strategy")),
        "output": copy.deepcopy(record.get("output", {"fields": [], "format": None})),
    }


def compare_semantics(first: dict[str, Any], second: dict[str, Any]) -> dict[str, Any]:
    left = canonical_semantics(first)
    right = canonical_semantics(second)
    differences = [key for key in left if left[key] != right.get(key)]
    return {"equivalent": not differences, "differences": differences}
