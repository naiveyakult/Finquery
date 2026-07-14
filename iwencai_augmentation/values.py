from __future__ import annotations

from typing import Any

from .config import SLOT_ORDER
from .slots import source_slot_map


POOL_DEFINITIONS = {
    "时间表达值池": ["时间点", "时间范围"],
    "股票名称/代码值池": ["股票名称", "股票代码"],
    "指标值池": ["指标"],
    "市场范围值池": ["市场范围"],
    "行业板块值池": ["行业板块"],
    "比较关系值池": ["比较关系"],
    "阈值值池": ["阈值"],
    "排除条件值池": ["排除条件"],
    "输出格式值池": ["输出格式"],
}


def build_value_pools(parsed: list[dict[str, Any]]) -> dict[str, Any]:
    by_slot: dict[str, dict[str, dict[str, Any]]] = {slot_type: {} for slot_type in SLOT_ORDER}
    for record in parsed:
        query_id = record["source_query_id"]
        for slot_type, slot_values in source_slot_map(record).items():
            for normalized_value in slot_values:
                bucket = by_slot.setdefault(slot_type, {})
                item = bucket.setdefault(
                    normalized_value,
                    {"slot_type": slot_type, "value": normalized_value, "count": 0, "source_query_ids": []},
                )
                item["count"] += 1
                if query_id not in item["source_query_ids"]:
                    item["source_query_ids"].append(query_id)

    result: dict[str, Any] = {}
    for pool_name, slot_types in POOL_DEFINITIONS.items():
        values = [item for slot_type in slot_types for item in by_slot.get(slot_type, {}).values()]
        result[pool_name] = sorted(values, key=lambda item: (-item["count"], item["slot_type"], item["value"]))
    result["_by_slot_type"] = {
        slot_type: sorted(values.values(), key=lambda item: (-item["count"], item["value"]))
        for slot_type, values in by_slot.items()
    }
    return result


def pool_values(pools: dict[str, Any], slot_type: str) -> list[str]:
    return [item["value"] for item in pools.get("_by_slot_type", {}).get(slot_type, []) if item["value"]]


def pool_provenance(pools: dict[str, Any], slot_type: str, value: str) -> list[str]:
    for item in pools.get("_by_slot_type", {}).get(slot_type, []):
        if item["value"] == value:
            return list(item["source_query_ids"])
    return []
