from __future__ import annotations

import copy
import hashlib
import json
import re
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

from .semantic import build_semantic_record, compare_semantics


DISPLAY_VALUES = {
    "stock": "股票",
    "industry": "行业",
    "index": "指数",
    "other": "金融实体",
    "percent": "%",
    "multiple": "倍",
    "count": "只",
    "number": "",
}

SLOT_LABELS = {
    "date": "日期",
    "time_range": "时间范围",
    "metric": "指标",
    "lower": "下限",
    "upper": "上限",
    "threshold": "阈值",
    "unit": "单位",
    "technical_pattern": "技术形态",
    "opaque_condition": "未解析条件",
    "exclusion": "排除条件",
    "target_entity": "目标实体",
    "market_scope": "市场范围",
    "output_field": "输出字段",
    "output_format": "输出格式",
    "order_expression": "排序指标",
    "limit": "数量",
}


def _stable_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _shape_node(node: dict[str, Any]) -> dict[str, Any]:
    node_type = node["node_type"]
    if node_type in {"all", "any"}:
        children = [_shape_node(child) for child in node.get("children", [])]
        children.sort(key=_stable_json)
        return {"node_type": node_type, "children": children}
    if node_type == "not":
        return {"node_type": "not", "child": _shape_node(node["child"])}
    result: dict[str, Any] = {
        "node_type": "predicate",
        "predicate_type": node["predicate_type"],
        "time_kind": (node.get("time_scope") or {}).get("kind"),
        "definition_required": bool(node.get("definition_required")),
    }
    if node["predicate_type"] in {"metric_range", "metric_compare"}:
        result["operator"] = node.get("operator")
    if node["predicate_type"] == "scope_exclusion":
        result["scope_type"] = node.get("scope_type")
    return result


def semantic_shape(record: dict[str, Any]) -> dict[str, Any]:
    return {
        "operation": record["operation"],
        "target": {"market_scope_count": len(record["target"].get("market_scope", []))},
        "where": _shape_node(record["where"]),
        "projection_count": len(record.get("projection", [])),
        "group_by_count": len(record.get("group_by", [])),
        "order_by": [item.get("direction") for item in record.get("order_by", [])],
        "has_limit": record.get("limit") is not None,
        "calculation_count": len(record.get("calculations", [])),
        "has_strategy": record.get("strategy") is not None,
        "has_output_format": bool(record.get("output", {}).get("format")),
    }


def semantic_shape_hash(record: dict[str, Any]) -> str:
    return hashlib.sha256(_stable_json(semantic_shape(record)).encode("utf-8")).hexdigest()


@dataclass
class SlotAllocator:
    counters: dict[str, int] = field(default_factory=dict)
    by_value: dict[tuple[str, str], str] = field(default_factory=dict)
    definitions: list[dict[str, Any]] = field(default_factory=list)
    bindings: dict[str, Any] = field(default_factory=dict)

    def allocate(self, slot_type: str, value: Any, source_path: str) -> str:
        serialized = _stable_json(value)
        key = (slot_type, serialized)
        if key in self.by_value:
            placeholder = self.by_value[key]
            for definition in self.definitions:
                if definition["placeholder"] == placeholder and source_path not in definition["source_paths"]:
                    definition["source_paths"].append(source_path)
            return placeholder
        self.counters[slot_type] = self.counters.get(slot_type, 0) + 1
        label = SLOT_LABELS[slot_type]
        placeholder = "{" + label + str(self.counters[slot_type]) + "}"
        display_value = DISPLAY_VALUES.get(value, value)
        self.by_value[key] = placeholder
        self.bindings[placeholder] = display_value
        self.definitions.append({
            "placeholder": placeholder,
            "slot_type": slot_type,
            "value_type": "number" if isinstance(value, (int, float)) else "string",
            "representative_value": display_value,
            "source_paths": [source_path],
        })
        return placeholder


def _slot_time_scope(scope: dict[str, Any] | None, allocator: SlotAllocator, path: str) -> dict[str, Any] | None:
    if not scope:
        return None
    slot_type = "date" if scope["kind"] == "date" else "time_range"
    return {"kind": scope["kind"], "value": allocator.allocate(slot_type, scope["value"], path + ".value")}


def _slot_node(node: dict[str, Any], allocator: SlotAllocator, path: str) -> dict[str, Any]:
    node_type = node["node_type"]
    if node_type in {"all", "any"}:
        return {
            "node_type": node_type,
            "children": [_slot_node(child, allocator, f"{path}.children[{index}]") for index, child in enumerate(node["children"])],
        }
    if node_type == "not":
        return {"node_type": "not", "child": _slot_node(node["child"], allocator, path + ".child")}
    predicate_type = node["predicate_type"]
    result: dict[str, Any] = {
        "node_type": "predicate",
        "predicate_type": predicate_type,
        "time_scope": _slot_time_scope(node.get("time_scope"), allocator, path + ".time_scope"),
        "definition_required": bool(node.get("definition_required")),
    }
    if predicate_type == "metric_range":
        unit = node["range"]["unit"]
        result.update({
            "lhs": {"expr_type": "metric_ref", "name": allocator.allocate("metric", node["lhs"]["name"], path + ".lhs.name")},
            "operator": node["operator"],
            "range": {
                "lower": allocator.allocate("lower", node["range"]["lower"], path + ".range.lower"),
                "upper": allocator.allocate("upper", node["range"]["upper"], path + ".range.upper"),
                "unit": None if unit == "number" else allocator.allocate("unit", unit, path + ".range.unit"),
            },
        })
    elif predicate_type == "metric_compare":
        unit = node["rhs"]["unit"]
        result.update({
            "lhs": {"expr_type": "metric_ref", "name": allocator.allocate("metric", node["lhs"]["name"], path + ".lhs.name")},
            "operator": node["operator"],
            "rhs": {
                "expr_type": "literal",
                "value": allocator.allocate("threshold", node["rhs"]["value"], path + ".rhs.value"),
                "unit": None if unit == "number" else allocator.allocate("unit", unit, path + ".rhs.unit"),
            },
        })
    elif predicate_type == "scope_exclusion":
        result.update({
            "scope_type": node["scope_type"],
            "value": allocator.allocate("exclusion", node["value"], path + ".value"),
        })
    else:
        text = node.get("text", "")
        slot_type = "technical_pattern" if node.get("definition_required") and text in {
            "多头排列", "空头排列", "趋势向上", "趋势向下", "形态较好", "金叉", "死叉", "放量", "缩量"
        } else "opaque_condition"
        result["text"] = allocator.allocate(slot_type, text, path + ".text")
    return result


def _slot_semantics(record: dict[str, Any]) -> tuple[dict[str, Any], SlotAllocator]:
    allocator = SlotAllocator()
    target = {
        "entity_type": allocator.allocate("target_entity", record["target"]["entity_type"], "target.entity_type"),
        "market_scope": [
            allocator.allocate("market_scope", value, f"target.market_scope[{index}]")
            for index, value in enumerate(record["target"].get("market_scope", []))
        ],
    }
    executable = {
        "schema_version": record["schema_version"],
        "operation": record["operation"],
        "target": target,
        "where": _slot_node(record["where"], allocator, "where"),
        "projection": [
            allocator.allocate("output_field", value, f"projection[{index}]")
            for index, value in enumerate(record.get("projection", []))
        ],
        "group_by": copy.deepcopy(record.get("group_by", [])),
        "order_by": [
            {
                "expression": allocator.allocate("order_expression", item["expression"], f"order_by[{index}].expression")
                if item.get("expression") else None,
                "direction": item.get("direction"),
            }
            for index, item in enumerate(record.get("order_by", []))
        ],
        "limit": allocator.allocate("limit", record["limit"], "limit") if record.get("limit") is not None else None,
        "calculations": copy.deepcopy(record.get("calculations", [])),
        "strategy": copy.deepcopy(record.get("strategy")),
        "output": {
            "fields": [],
            "format": allocator.allocate("output_format", record["output"]["format"], "output.format")
            if record.get("output", {}).get("format") else None,
        },
    }
    executable["output"]["fields"] = list(executable["projection"])
    return executable, allocator


def _logic_signature(node: dict[str, Any]) -> list[str]:
    if node["node_type"] in {"all", "any"}:
        values = [node["node_type"].upper()]
        for child in node["children"]:
            values.extend(_logic_signature(child))
        return values
    if node["node_type"] == "not":
        return ["NOT", *_logic_signature(node["child"])]
    return [node["predicate_type"].upper(), str(node.get("operator", "")).upper()]


def _representative_key(record: dict[str, Any]) -> tuple[Any, ...]:
    status_rank = {"passed": 0, "pending_review": 1, "rejected": 2}
    return (
        status_rank.get(record.get("validation_status"), 3),
        len(record.get("unmapped_fragments", [])),
        len(record["raw_query"]),
        record["query_id"],
    )


def build_semantic_templates(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for record in records:
        if record.get("validation_status") == "rejected":
            continue
        groups[semantic_shape_hash(record)].append(record)
    templates: list[dict[str, Any]] = []
    for shape_hash, rows in sorted(groups.items()):
        rows = sorted(rows, key=_representative_key)
        representative = rows[0]
        executable, allocator = _slot_semantics(representative)
        template = {
            "template_id": "T_" + shape_hash[:12],
            "schema_version": representative["schema_version"],
            "executable_template": executable,
            "readable_templates": {},
            "slot_definitions": allocator.definitions,
            "representative_bindings": allocator.bindings,
            "logic_signature": "_".join([representative["operation"].upper(), *_logic_signature(representative["where"])]).strip("_"),
            "representative_query_id": representative["query_id"],
            "representative_query": representative["raw_query"],
            "representative_semantics": representative,
            "source_query_ids": sorted(row["query_id"] for row in rows),
            "support_count": len(rows),
            "review_status": "pending",
        }
        template["readable_templates"] = generate_readable_variants(template)
        templates.append(template)
    return sorted(templates, key=lambda item: item["template_id"])


def _render_predicate(node: dict[str, Any]) -> str:
    prefix = (node.get("time_scope") or {}).get("value") or ""
    predicate_type = node["predicate_type"]
    if predicate_type == "metric_range":
        unit = node["range"].get("unit") or ""
        return f"{prefix}{node['lhs']['name']}在{node['range']['lower']}{unit}至{node['range']['upper']}{unit}之间"
    if predicate_type == "metric_compare":
        relation = {"gt": "大于", "gte": "不低于", "lt": "小于", "lte": "不高于", "eq": "等于"}.get(node["operator"], node["operator"])
        unit = node["rhs"].get("unit") or ""
        return f"{prefix}{node['lhs']['name']}{relation}{node['rhs']['value']}{unit}"
    if predicate_type == "scope_exclusion":
        return "排除" + node["value"]
    if node.get("text"):
        verb = "呈" if "技术形态" in node["text"] else ""
        return prefix + verb + node["text"]
    return ""


def _render_where(node: dict[str, Any], style: str) -> str:
    if node["node_type"] == "predicate":
        return _render_predicate(node)
    if node["node_type"] == "not":
        child = node["child"]
        if child.get("predicate_type") == "scope_exclusion":
            return _render_predicate(child)
        return "不满足（" + _render_where(child, style) + "）"
    separator = "或" if node["node_type"] == "any" else ("，同时" if style == "colloquial" else "、")
    rendered = [_render_where(child, style) for child in node.get("children", [])]
    rendered = [value for value in rendered if value]
    return separator.join(rendered)


def _render_query(executable: dict[str, Any], style: str) -> str:
    target = "".join(executable["target"].get("market_scope", [])) + executable["target"]["entity_type"]
    where = _render_where(executable["where"], style)
    operation = executable["operation"]
    if operation == "filter":
        if style == "standard":
            text = f"筛选{where}的{target}"
        elif style == "concise":
            text = f"{where}的{target}有哪些"
        else:
            text = f"帮我找出{where}的{target}"
    elif operation == "rank":
        text = f"按条件{where}对{target}进行排序"
    elif operation == "aggregate":
        text = f"统计满足{where}的{target}"
    elif operation == "compare":
        text = f"比较满足{where}的{target}"
    elif operation == "backtest":
        text = f"回测{target}，条件为{where or '给定条件'}"
    elif operation == "strategy":
        text = f"对{target}执行{where or '给定条件'}的交易策略计算"
    else:
        text = f"查询{where}的{target}"
    if executable.get("order_by"):
        item = executable["order_by"][0]
        direction = "从高到低" if item["direction"] == "desc" else "从低到高"
        text += f"，按{item.get('expression') or '指定指标'}{direction}排序"
    if executable.get("limit"):
        text += f"，取前{executable['limit']}"
    if executable.get("projection"):
        text += "，输出" + "、".join(executable["projection"])
    if executable.get("output", {}).get("format"):
        text += "，以" + executable["output"]["format"] + "展示"
    return text.rstrip("。？?") + ("？" if style == "concise" else "。")


def generate_readable_variants(template: dict[str, Any]) -> dict[str, str]:
    return {
        style: _render_query(template["executable_template"], style)
        for style in ("standard", "concise", "colloquial")
    }


def instantiate_template(template: dict[str, Any], style: str) -> str:
    text = template["readable_templates"][style]
    for placeholder, value in sorted(template["representative_bindings"].items(), key=lambda item: -len(item[0])):
        text = text.replace(placeholder, str(value))
    return text


def validate_generated_variant(template: dict[str, Any], style: str, text: str) -> dict[str, Any]:
    source = template["representative_semantics"]
    generated = build_semantic_record(text, template["representative_query_id"] + ":" + style)
    comparison = compare_semantics(source, generated)
    return {
        **comparison,
        "style": style,
        "generated_semantics": generated,
        "validation_errors": generated.get("validation_errors", []),
    }


def generated_query_rows(templates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for template in templates:
        for style in ("standard", "concise", "colloquial"):
            text = instantiate_template(template, style)
            validation = validate_generated_variant(template, style, text)
            rows.append({
                "generated_id": f"{template['template_id']}:{style}",
                "template_id": template["template_id"],
                "representative_query_id": template["representative_query_id"],
                "style": style,
                "generated_query": text,
                "equivalent": validation["equivalent"],
                "semantic_differences": validation["differences"],
                "validation_errors": validation["validation_errors"],
                "generated_semantics": validation["generated_semantics"],
                "review_status": "pending" if validation["equivalent"] else "needs_review",
            })
    return rows
