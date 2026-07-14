from __future__ import annotations

import hashlib
import re
from collections import Counter
from difflib import SequenceMatcher
from typing import Any

from .config import COMPLEX_PATTERN, HIGH_RISK_PATTERN
from .quality import threshold_unit
from .slots import source_slot_map
from .templates import make_template_key
from .values import pool_provenance, pool_values


METRIC_FAMILIES = (
    {"MACD", "KDJ", "RSI", "BIAS"},
    {"MA5", "MA10", "MA20", "MA60"},
    {"成交额", "竞价金额", "封单额"},
    {"成交量", "竞价量", "放量", "缩量", "地量", "天量"},
    {"换手率", "涨跌幅", "涨幅", "跌幅", "振幅"},
    {"股价", "收盘价", "开盘价", "最高价", "最低价"},
    {"流通市值", "总市值", "市值"},
    {"主力净流入", "北向资金", "大单净额", "DDX", "DDE"},
    {"涨停", "跌停", "连板", "首板", "炸板"},
    {"ROE", "净利润", "营收", "营业收入", "毛利率", "净利率", "资产负债率"},
    {"PE", "PB", "市盈率"},
)

MARKET_FAMILIES = (
    {"主板", "沪深主板", "沪市主板", "深市主板", "创业板", "科创板", "北交所", "北证A股"},
    {"上证50", "沪深300", "中证500", "中证1000"},
    {"A股", "沪深A股", "沪市", "深市"},
    {"ETF", "LOF"},
)

COMPARE_FAMILIES = (
    {"大于", "高于", "超过", "不低于", "不小于", "不少于", "以上", ">", ">=", "≥"},
    {"小于", "低于", "不高于", "不大于", "不超过", "以下", "以内", "<", "<=", "≤", "＜"},
    {"等于", "=", "＝"},
    {"为正", "为负"},
)


def _stable_index(seed: int, *parts: str, modulo: int) -> int:
    digest = hashlib.sha256((str(seed) + "|" + "|".join(parts)).encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big") % modulo


def _choose_replacement(values: list[str], current: str, seed: int, *key_parts: str) -> str | None:
    choices = sorted({value for value in values if value != current and len(value) <= 24})
    if not choices:
        return None
    return choices[_stable_index(seed, *key_parts, modulo=len(choices))]


def _family_values(current: str, families: tuple[set[str], ...], values: list[str]) -> list[str]:
    family = next((group for group in families if current in group), None)
    return [value for value in values if value in family] if family else []


def _threshold_shape(value: str) -> tuple[str, str]:
    shape = "range" if re.search(r"\d\s*(?:-|－|~|至)\s*\d", value) else "scalar"
    return threshold_unit(value), shape


def _time_shape(value: str, query: str, start: int, end: int) -> tuple[str, str]:
    following = query[end:end + 2]
    forward_context = query[max(0, start - 2):min(len(query), end + 40)]
    if re.fullmatch(r"\d+日", value) and (following.startswith("线") or "均线" in forward_context):
        return "moving_average_period", "日"
    if "交易日" in value:
        return "window" if re.search(r"近|最近|过去|前", value) else "period", "交易日"
    if re.search(r"近|最近|过去|前", value):
        unit_match = re.search(r"日|天|周|月|年", value)
        return "window", unit_match.group(0) if unit_match else ""
    unit_match = re.search(r"日|天|周|月|年", value)
    return "period", unit_match.group(0) if unit_match else ""


def _exclude_family(value: str) -> str:
    if "ST" in value.upper():
        return "st"
    if any(name in value for name in ["科创板", "创业板", "北交所"]):
        return "market"
    if any(name in value for name in ["减持", "立案", "停牌", "新股"]):
        return "event"
    return "other"


def _lineage_base(record: dict[str, Any], template: dict[str, Any]) -> dict[str, Any]:
    return {
        "source_query_id": record["source_query_id"],
        "source_query": record["source_query"],
        "normalized_query": record["normalized_query"],
        "normalization_status": record["normalization_status"],
        "normalization_review_reasons": record["review_reasons"],
        "source_semantics": {
            "conditions": record["conditions"],
            "exclusions": record["exclusions"],
            "market_scopes": record["market_scopes"],
            "semantic_slots": record["semantic_slot_map"],
        },
        "requested_output_fields": record["requested_output_fields"],
        "default_output_fields": record["default_output_fields"],
        "result_metrics": record["result_metrics"],
        "output_field_source": record["output_field_source"],
        "category_id": record["category_id"],
        "category_name": record["category_name"],
        "template_id": template["template_id"],
        "skeleton": record["skeleton"],
        "slots": source_slot_map(record),
    }


def _same_slot_source(slots: dict[str, list[str]]) -> dict[str, str]:
    return {slot_type: "same_as_source" for slot_type in slots}


def paraphrase_query(query: str) -> str | None:
    replacements = [
        ("有哪些", "帮我筛选出哪些"),
        ("哪些", "请筛选哪些"),
        ("选股条件：", "按这些条件筛选："),
        ("筛选出来", "找出来"),
        ("筛选", "帮我筛选"),
        ("排名", "按排名"),
        ("大于", "超过"),
        ("小于", "低于"),
    ]
    for old, new in replacements:
        if old in query and new not in query:
            return query.replace(old, new, 1)
    if len(query) <= 80 and not query.startswith("帮我"):
        return "帮我筛选" + query
    return None


def _substitute_slot(query: str, record: dict[str, Any], pools: dict[str, Any], seed: int) -> dict[str, Any] | None:
    priority = ["市场范围", "行业板块", "排除条件", "比较关系", "阈值", "指标", "时间范围"]
    candidates = sorted(
        [slot for slot in record["slot_objects"] if slot.slot_type in priority],
        key=lambda slot: (priority.index(slot.slot_type), slot.start),
    )
    for slot in candidates:
        if slot.slot_type == "阈值" and any(
            condition.get("condition_type") == "metric_range" for condition in record.get("conditions", [])
        ):
            continue
        if slot.slot_type == "市场范围" and slot.normalized_value in {
            item["value"] for item in record.get("exclusions", [])
        }:
            continue
        values = pool_values(pools, slot.slot_type)
        if slot.slot_type == "阈值":
            shape = _threshold_shape(slot.normalized_value)
            values = [value for value in values if _threshold_shape(value) == shape]
            values = [
                value for value in values
                if not (match := re.search(r"(\d+(?:\.\d+)?)\s*(?:-|－|~|至)\s*(\d+(?:\.\d+)?)", value))
                or float(match.group(1)) <= float(match.group(2))
            ]
        elif slot.slot_type == "指标":
            values = _family_values(slot.normalized_value, METRIC_FAMILIES, values)
        elif slot.slot_type == "市场范围":
            values = _family_values(slot.normalized_value, MARKET_FAMILIES, values)
            existing = set(source_slot_map(record).get("市场范围", []))
            values = [value for value in values if value not in existing]
        elif slot.slot_type == "比较关系":
            values = _family_values(slot.normalized_value, COMPARE_FAMILIES, values)
        elif slot.slot_type == "排除条件":
            family = _exclude_family(slot.normalized_value)
            values = [value for value in values if _exclude_family(value) == family]
            existing = set(source_slot_map(record).get("排除条件", []))
            values = [value for value in values if value not in existing]
        elif slot.slot_type == "时间范围":
            shape = _time_shape(slot.normalized_value, query, slot.start, slot.end)
            if shape[0] == "moving_average_period":
                values = [value for value in values if re.fullmatch(r"\d+日", value)]
            else:
                values = [value for value in values if _time_shape(value, value, 0, len(value)) == shape]
        replacement = _choose_replacement(values, slot.normalized_value, seed, record["source_query_id"], slot.slot_type)
        if not replacement:
            continue
        updated_slots = source_slot_map(record)
        updated_slots[slot.slot_type] = [replacement if value == slot.normalized_value else value for value in updated_slots[slot.slot_type]]
        return {
            "synthetic_query": query.replace(slot.value, replacement, 1),
            "slots": updated_slots,
            "slot_value_source": {slot.slot_type: "observed_slot_value_pool"},
            "slot_value_provenance": {
                slot.slot_type: {
                    "original_value": slot.normalized_value,
                    "new_value": replacement,
                    "source_query_ids": pool_provenance(pools, slot.slot_type, replacement),
                    "source_span": [slot.start, slot.end],
                }
            },
            "substituted_slot_type": slot.slot_type,
        }
    return None


def _perturb_time(query: str, record: dict[str, Any], pools: dict[str, Any], seed: int) -> dict[str, Any] | None:
    time_slots = [slot for slot in record["slot_objects"] if slot.slot_type in {"时间点", "时间范围"}]
    if not time_slots or len(time_slots) > 2:
        return None
    slot = time_slots[0]
    if query.count(slot.value) > 1:
        return None
    values = [value for value in pool_values(pools, slot.slot_type) if not re.search(r"明日|明天|未来", value)]
    if slot.slot_type == "时间范围":
        shape = _time_shape(slot.normalized_value, query, slot.start, slot.end)
        if shape[0] == "moving_average_period":
            values = [value for value in values if re.fullmatch(r"\d+日", value)]
        else:
            values = [value for value in values if _time_shape(value, value, 0, len(value)) == shape]
    elif slot.slot_type == "时间点":
        is_relative = bool(re.fullmatch(r"今日|今天|昨日|昨天|当天|当日|本周|上周|本月|上月", slot.normalized_value))
        values = [
            value for value in values
            if bool(re.fullmatch(r"今日|今天|昨日|昨天|当天|当日|本周|上周|本月|上月", value)) == is_relative
        ]
    replacement = _choose_replacement(values, slot.normalized_value, seed, record["source_query_id"], "time")
    if not replacement:
        return None
    return {
        "synthetic_query": query.replace(slot.value, replacement, 1),
        "slot_value_provenance": {
            "时间表达": {
                "slot_type": slot.slot_type,
                "original_value": slot.normalized_value,
                "new_value": replacement,
                "source_query_ids": pool_provenance(pools, slot.slot_type, replacement),
                "source_span": [slot.start, slot.end],
            }
        },
    }


def _clean_fragment(fragment: str) -> str:
    value = re.sub(r"^(?:且|并且|同时|或者|或)", "", fragment.strip())
    value = re.sub(r"(?:的)?(?:沪深)?A股(?:有哪些|哪些)?[？?]?$", "", value)
    value = re.sub(r"(?:的)?股票(?:有哪些|哪些)?[？?]?$", "", value)
    return value.strip("，,；;。？?")


def _condition_fragments(parsed: list[dict[str, Any]]) -> list[tuple[str, str, int, list[str]]]:
    counts: Counter[tuple[str, str]] = Counter()
    sources: dict[tuple[str, str], set[str]] = {}
    for record in parsed:
        if record["risk_level"] == "high" or len(record["working_query"]) > 120:
            continue
        for raw in re.split(r"[，,；;。]", record["working_query"]):
            fragment = _clean_fragment(raw)
            if 4 <= len(fragment) <= 30 and COMPLEX_PATTERN.search(fragment) and not HIGH_RISK_PATTERN.search(fragment):
                counts[(record["action_type"], fragment)] += 1
                sources.setdefault((record["action_type"], fragment), set()).add(record["source_query_id"])
    minimum = 2 if len(parsed) >= 50 else 1
    return [
        (action, fragment, count, sorted(sources[(action, fragment)]))
        for (action, fragment), count in sorted(counts.items(), key=lambda item: (-item[1], item[0][0], item[0][1]))
        if count >= minimum
    ]


def _choose_fragment(
    record: dict[str, Any], fragments: list[tuple[str, str, int, list[str]]], seed: int
) -> tuple[str, list[str]] | None:
    candidates = [
        (fragment, source_ids)
        for action, fragment, _, source_ids in fragments
        if action == record["action_type"]
        and fragment not in record["working_query"]
        and SequenceMatcher(None, record["working_query"], fragment).ratio() < 0.55
    ]
    if not candidates:
        candidates = [
            (fragment, source_ids) for _, fragment, _, source_ids in fragments
            if fragment not in record["working_query"] and SequenceMatcher(None, record["working_query"], fragment).ratio() < 0.55
        ]
    if not candidates:
        return None
    return candidates[_stable_index(seed, record["source_query_id"], "fragment", modulo=len(candidates))]


def generate_candidates(
    parsed: list[dict[str, Any]],
    templates: list[dict[str, Any]],
    pools: dict[str, Any],
    seed: int,
) -> list[dict[str, Any]]:
    template_by_key = {template["_template_key"]: template for template in templates}
    fragments = _condition_fragments(parsed)
    candidates: list[dict[str, Any]] = []

    for record in parsed:
        if (
            not 8 <= len(record["working_query"]) <= 120
            or record["risk_level"] == "high"
            or record["normalization_status"] == "拒绝"
        ):
            continue
        template = template_by_key.get(make_template_key(record["action_type"], record["slot_signature"], record["risk_level"]))
        if not template:
            continue
        query = record["working_query"]
        slots = source_slot_map(record)
        base = _lineage_base(record, template)

        paraphrase = paraphrase_query(query)
        if paraphrase and paraphrase != query:
            candidates.append({
                **base,
                "synthetic_query": paraphrase,
                "augmentation_type": "paraphrase_same_slots",
                "risk_level": record["risk_level"],
                "slot_value_source": _same_slot_source(slots),
                "slot_value_provenance": {"source_query_ids": [record["source_query_id"]]},
            })

        substitution = _substitute_slot(query, record, pools, seed)
        if substitution and substitution["synthetic_query"] != query:
            substitution_risk = "medium" if substitution["substituted_slot_type"] in {"指标", "比较关系"} else record["risk_level"]
            candidates.append({
                **base,
                **substitution,
                "augmentation_type": "slot_substitution",
                "risk_level": substitution_risk,
            })

        perturbed = _perturb_time(query, record, pools, seed)
        if perturbed and perturbed["synthetic_query"] != query:
            candidates.append({
                **base,
                **perturbed,
                "augmentation_type": "time_perturbation",
                "risk_level": record["risk_level"],
                "slot_value_source": {"时间表达": "observed_slot_value_pool"},
            })

        if "输出格式" not in slots and len(query) <= 90 and record["risk_level"] == "low":
            fields = record["requested_output_fields"] or record["default_output_fields"]
            field_text = "、".join(fields)
            output_suffixes = [
                f"，并用表格输出{field_text}。",
                f"，结果请以列表展示{field_text}。",
            ]
            suffix = output_suffixes[_stable_index(seed, record["source_query_id"], "output", modulo=len(output_suffixes))]
            candidates.append({
                **base,
                "synthetic_query": query.rstrip("？?。；;，,") + suffix,
                "augmentation_type": "output_format_expansion",
                "risk_level": "low",
                "slot_value_source": {"输出格式": "external_or_manual_value:safe_output_format_suffix"},
                "slot_value_provenance": {"输出格式": {"source": "approved_manual_pattern"}},
            })

        if record["risk_level"] == "low":
            fragment_result = _choose_fragment(record, fragments, seed)
            if fragment_result:
                fragment, fragment_source_ids = fragment_result
                candidates.append({
                    **base,
                    "synthetic_query": query.rstrip("？?。；;，,") + "，且" + fragment + "。",
                    "augmentation_type": "condition_composition",
                    "risk_level": "medium",
                    "slot_value_source": {"组合条件": "observed_cooccurring_condition_fragment"},
                    "slot_value_provenance": {
                        "组合条件": {"fragment": fragment, "source_query_ids": fragment_source_ids}
                    },
                    "composed_condition_count": 2,
                })

    return candidates
