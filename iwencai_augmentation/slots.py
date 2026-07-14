from __future__ import annotations

import re
from collections import Counter
from typing import Any

from .config import (
    CATEGORY_ID,
    CATEGORY_NAME,
    DICT_PATTERNS,
    HIGH_RISK_PATTERN,
    INVESTMENT_ADVICE_PATTERN,
    NORMALIZE_VALUE,
    REGEX_PATTERNS,
    SLOT_ORDER,
    STOCK_NAME_BLACKLIST,
)
from .models import SlotMatch
from .normalization import normalize_query


def clean_query(text: Any) -> str:
    return re.sub(r"\s+", "", str(text or "").strip())


def normalize_slot_value(value: str) -> str:
    stripped = value.strip()
    upper = stripped.upper()
    if upper in {"MACD", "KDJ", "RSI", "BIAS", "MA5", "MA10", "MA20", "MA60", "PE", "PB", "ROE", "DDX", "DDE", "ETF", "LOF", "CPO", "AI"}:
        return upper
    return NORMALIZE_VALUE.get(stripped, stripped)


def _dict_regex(values: list[str]) -> re.Pattern[str]:
    ordered = sorted(set(values), key=lambda value: (-len(value), value))
    return re.compile("|".join(re.escape(value) for value in ordered), re.IGNORECASE) if ordered else re.compile(r"a^")


DICT_REGEXES = {slot_type: _dict_regex(values) for slot_type, values in DICT_PATTERNS.items()}


def _add_match(matches: list[SlotMatch], slot_type: str, value: str, start: int, end: int) -> None:
    if value and start >= 0 and end > start:
        matches.append(SlotMatch(slot_type, value, normalize_slot_value(value), start, end))


def resolve_overlaps(matches: list[SlotMatch]) -> list[SlotMatch]:
    priority = {slot_type: index for index, slot_type in enumerate(SLOT_ORDER)}
    ranked = sorted(
        matches,
        key=lambda match: (-(match.end - match.start), priority.get(match.slot_type, 99), match.start, match.value),
    )
    kept: list[SlotMatch] = []
    for match in ranked:
        if any(not (match.end <= existing.start or match.start >= existing.end) for existing in kept):
            continue
        kept.append(match)
    return sorted(kept, key=lambda match: (match.start, match.end, match.slot_type))


def _rough_stock_names(text: str, occupied: list[tuple[int, int]]) -> list[SlotMatch]:
    results: list[SlotMatch] = []
    occupied_ranges = occupied[:]
    patterns = [
        re.compile(r"([\u4e00-\u9fa5]{2,8})(?:股票|股)(?=[，,。；;、?？的])"),
        re.compile(r"(?:查询|看一下|统计)([\u4e00-\u9fa5]{2,8}?)(?=的)"),
        re.compile(r"([\u4e00-\u9fa5]{2,8})\s*(?:\(|（)?(?:[03689]\d{5})(?:\)|）)?"),
    ]
    for pattern in patterns:
        for match in pattern.finditer(text):
            value = match.group(1)
            if value in STOCK_NAME_BLACKLIST or any(word in value for word in STOCK_NAME_BLACKLIST):
                continue
            start, end = match.span(1)
            if any(not (end <= left or start >= right) for left, right in occupied_ranges):
                continue
            results.append(SlotMatch("股票名称", value, value, start, end))
            occupied_ranges.append((start, end))
    return results


def identify_slots(text: str) -> list[SlotMatch]:
    query = clean_query(text)
    matches: list[SlotMatch] = []
    for slot_type in SLOT_ORDER:
        for pattern in REGEX_PATTERNS.get(slot_type, []):
            for match in pattern.finditer(query):
                _add_match(matches, slot_type, match.group(0), match.start(), match.end())
        dictionary = DICT_REGEXES.get(slot_type)
        if dictionary:
            for match in dictionary.finditer(query):
                _add_match(matches, slot_type, match.group(0), match.start(), match.end())

    resolved = resolve_overlaps(matches)
    resolved.extend(_rough_stock_names(query, [(match.start, match.end) for match in resolved]))
    return resolve_overlaps(resolved)


def delexicalize(text: str, slots: list[SlotMatch]) -> str:
    parts: list[str] = []
    cursor = 0
    counts: Counter[str] = Counter()
    repeated = {slot_type for slot_type, count in Counter(slot.slot_type for slot in slots).items() if count > 1}
    for slot in slots:
        parts.append(text[cursor:slot.start])
        counts[slot.slot_type] += 1
        suffix = str(counts[slot.slot_type]) if slot.slot_type in repeated else ""
        parts.append("{" + slot.slot_type + suffix + "}")
        cursor = slot.end
    parts.append(text[cursor:])
    return "".join(parts)


def skeleton_norm(skeleton: str) -> str:
    normalized = skeleton
    for token in ["请问", "麻烦", "帮忙", "帮我", "给我", "看一下", "查一下", "找出", "把"]:
        normalized = normalized.replace(token, "")
    normalized = re.sub(r"[？?。！!]", "", normalized)
    normalized = re.sub(r"[，,；;、]+", ",", normalized)
    normalized = re.sub(r"\s+", "", normalized)
    normalized = re.sub(r"\{([^}0-9]+)\d+\}", r"{\1}", normalized)
    return normalized.strip(",")


def slot_signature(slots: list[SlotMatch]) -> list[str]:
    priority = {slot_type: index for index, slot_type in enumerate(SLOT_ORDER)}
    return sorted({slot.slot_type for slot in slots}, key=lambda slot_type: priority.get(slot_type, 99))


def classify_action(text: str, slots: list[SlotMatch]) -> str:
    if "回测" in text:
        return "历史回测"
    if any(word in text for word in ["买入", "卖出", "止盈", "止损", "建仓", "清仓"]):
        return "交易策略计算"
    if any(word in text for word in ["排名", "排序", "前10", "前20", "最高", "最低", "从高到低", "从低到高"]):
        return "指标排序"
    unique_time_points = {slot.normalized_value for slot in slots if slot.slot_type == "时间点"}
    if len(unique_time_points) >= 2:
        return "多日期对比"
    if any(slot.slot_type == "输出格式" for slot in slots):
        return "输出格式约束"
    if any(word in text for word in ["筛选", "选股", "条件", "哪些", "有哪些", "找出"]):
        return "多条件筛选"
    return "其他"


def complexity_tags(text: str, slots: list[SlotMatch]) -> list[str]:
    tags: list[str] = []
    if len(slots) >= 6:
        tags.append("多槽位")
    if len(text) >= 120:
        tags.append("超长")
    if sum(slot.slot_type in {"比较关系", "阈值"} for slot in slots) >= 3:
        tags.append("多阈值")
    if any(slot.slot_type == "策略动作" for slot in slots):
        tags.append("策略/回测")
    if len({slot.normalized_value for slot in slots if slot.slot_type == "时间点"}) >= 2:
        tags.append("多日期")
    if any(slot.slot_type == "输出格式" for slot in slots):
        tags.append("输出约束")
    return tags


def risk_level(text: str, action_type: str, tags: list[str]) -> str:
    if (
        INVESTMENT_ADVICE_PATTERN.search(text)
        or HIGH_RISK_PATTERN.search(text)
        or len(text) >= 160
        or action_type in {"历史回测", "交易策略计算"}
        or "策略/回测" in tags
    ):
        return "high"
    if len(text) >= 100 or "多阈值" in tags or action_type in {"多日期对比", "输出格式约束"}:
        return "medium"
    return "low"


def source_slot_map(record: dict[str, Any]) -> dict[str, list[str]]:
    if record.get("semantic_slot_map"):
        return {slot_type: list(values) for slot_type, values in record["semantic_slot_map"].items()}
    result: dict[str, list[str]] = {}
    for slot in record["slot_objects"]:
        result.setdefault(slot.slot_type, []).append(slot.normalized_value)
    return result


def _semantic_slot_map(normalization: dict[str, Any], detected_slots: list[SlotMatch]) -> dict[str, list[str]]:
    result: dict[str, list[str]] = {}
    excluded_values = {item["value"] for item in normalization["exclusions"]}
    for slot in detected_slots:
        if slot.slot_type == "市场范围" and slot.normalized_value in excluded_values:
            continue
        result.setdefault(slot.slot_type, []).append(slot.normalized_value)

    semantic: dict[str, list[str]] = {}
    if normalization["market_scopes"]:
        semantic["市场范围"] = normalization["market_scopes"]
    if normalization["exclusions"]:
        semantic["排除条件"] = [f"排除{item['value']}" for item in normalization["exclusions"]]
    for condition in normalization["conditions"]:
        date = condition.get("date")
        if date:
            slot_type = "时间点" if re.search(r"月\d{1,2}日|[-/.]\d{1,2}[-/.]\d{1,2}|今日|今天|昨日|昨天|当天|当日", date) else "时间范围"
            semantic.setdefault(slot_type, []).append(date)
        if condition.get("metric"):
            semantic.setdefault("指标", []).append(normalize_slot_value(condition["metric"]))
        if condition.get("signal"):
            semantic.setdefault("技术信号", []).append(condition["signal"])
        operator = condition.get("operator")
        if operator:
            semantic.setdefault("比较关系", []).append(operator)
        if condition.get("lower") is not None:
            lower = str(condition["lower"])
            upper = condition.get("upper")
            unit = condition.get("unit") or ""
            suffix = {"percent": "%", "multiple": "倍", "count": "只", "number": ""}.get(unit, unit)
            value = lower + suffix
            if upper is not None:
                value += "-" + str(upper) + suffix
            semantic.setdefault("阈值", []).append(value)
    if normalization.get("output_format"):
        semantic["输出格式"] = [normalization["output_format"]]

    for slot_type, values in semantic.items():
        result[slot_type] = list(dict.fromkeys(values))
    return {slot_type: list(dict.fromkeys(values)) for slot_type, values in result.items() if values}


def parse_record(row: dict[str, Any], index: int) -> dict[str, Any]:
    raw_query = str(row.get("q") or row.get("query") or "")
    query = clean_query(raw_query)
    source_query_id = str(row.get("case_id") or row.get("trace_id") or f"Q{index:06d}")
    normalization = normalize_query(raw_query, source_query_id)
    working_query = clean_query(normalization["normalized_query"])
    slots = identify_slots(working_query)
    skeleton = delexicalize(working_query, slots)
    semantic_slots = _semantic_slot_map(normalization, slots)
    priority = {slot_type: index for index, slot_type in enumerate(SLOT_ORDER)}
    signature = sorted(semantic_slots, key=lambda slot_type: priority.get(slot_type, 99))
    action = classify_action(working_query, slots)
    if normalization["task_action"] == "比较" and len(normalization["unique_dates"]) >= 2:
        action = "多日期对比"
    elif normalization["task_action"] == "筛选" and not normalization["requested_output_fields"]:
        action = "多条件筛选"
    tags = complexity_tags(working_query, slots)
    row_risk = risk_level(working_query, action, tags)
    if normalization["normalization_status"] == "待审核" and row_risk == "low":
        row_risk = "medium"
    if normalization["normalization_status"] == "拒绝":
        row_risk = "high"
    return {
        "source_query_id": source_query_id,
        "source_index": index,
        "source_query": raw_query,
        "working_query": working_query,
        **{key: value for key, value in normalization.items() if key not in {"query_id", "raw_query"}},
        "category_id": str(row.get("c") or row.get("category_id") or CATEGORY_ID),
        "category_name": str(row.get("n") or row.get("category_name") or CATEGORY_NAME),
        "reason": str(row.get("r") or row.get("reason") or ""),
        "length": int(row.get("l") or len(query)),
        "is_multi_turn": bool(row.get("m")),
        "slots": [
            {
                "type": slot.slot_type,
                "value": slot.value,
                "normalized_value": slot.normalized_value,
                "start": slot.start,
                "end": slot.end,
            }
            for slot in slots
        ],
        "slot_objects": slots,
        "semantic_slot_map": semantic_slots,
        "skeleton": skeleton,
        "skeleton_norm": skeleton_norm(skeleton),
        "slot_signature": signature,
        "action_type": action,
        "complexity_tags": tags,
        "risk_level": row_risk,
    }
