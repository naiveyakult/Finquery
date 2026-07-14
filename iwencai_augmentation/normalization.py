from __future__ import annotations

import re
from typing import Any

from .config import DICT_PATTERNS


DATE_PATTERN = r"(?:\d{4}年)?\d{1,2}月\d{1,2}日|\d{4}[-/.]\d{1,2}[-/.]\d{1,2}|今日|今天|昨日|昨天|当天|当日"
TIME_PATTERN = rf"(?:{DATE_PATTERN})|(?:近|最近|过去|前)?[一二三四五六七八九十百\d]+(?:个交易日|交易日|日|天|周|月|年)"
UNIT_PATTERN = r"%|％|亿元|亿|万元|万|元|倍|只"
RANGE_SEPARATOR = r"-|－|~|至"

METRICS = sorted(set(DICT_PATTERNS["指标"]), key=lambda value: (-len(value), value))
METRIC_PATTERN = "|".join(re.escape(value) for value in METRICS)
SIGNALS = ("多头排列", "空头排列", "金叉", "死叉", "趋势向上", "趋势向下", "放量", "缩量")
AMBIGUOUS_SIGNALS = {"多头排列", "空头排列", "趋势向上", "趋势向下", "形态较好"}
EXCLUSION_TARGETS = ("北交所", "科创板", "创业板", "ST", "st", "停牌", "新股")
OUTPUT_FIELDS = (
    "股票代码", "证券代码", "代码", "股票名称", "股票简称", "证券简称", "名称",
    *METRICS,
)


def _dedupe(values: list[str]) -> list[str]:
    return list(dict.fromkeys(values))


def _number(value: str) -> int | float:
    numeric = float(value)
    return int(numeric) if numeric.is_integer() else numeric


def _normalize_unit(unit: str | None) -> str:
    if unit in {"%", "％"}:
        return "percent"
    if unit in {"亿元", "亿", "万元", "万", "元"}:
        return unit
    if unit == "倍":
        return "multiple"
    if unit == "只":
        return "count"
    return "number"


def _display_number(value: int | float) -> str:
    return str(int(value)) if isinstance(value, float) and value.is_integer() else str(value)


def _display_bound(value: int | float, unit: str) -> str:
    suffix = {
        "percent": "%",
        "multiple": "倍",
        "count": "只",
        "number": "",
    }.get(unit, unit)
    return _display_number(value) + suffix


def _normalize_output_field(value: str) -> str:
    if value in {"证券代码", "代码"}:
        return "股票代码"
    if value in {"股票名称", "证券简称", "名称"}:
        return "股票简称"
    return value


def _longest_non_overlapping_matches(text: str, values: tuple[str, ...] | list[str]) -> list[tuple[int, int, str]]:
    candidates: list[tuple[int, int, str]] = []
    for value in set(values):
        for match in re.finditer(re.escape(value), text, re.I):
            candidates.append((match.start(), match.end(), value))
    candidates.sort(key=lambda item: (item[0], -(item[1] - item[0]), item[2]))
    kept: list[tuple[int, int, str]] = []
    for candidate in candidates:
        if any(not (candidate[1] <= start or candidate[0] >= end) for start, end, _ in kept):
            continue
        kept.append(candidate)
    return sorted(kept)


def _extract_output_fields(query: str) -> tuple[list[str], str | None, tuple[int, int] | None]:
    marker = re.search(r"(?:输出|显示|给出|展示|返回)", query)
    if not marker:
        return [], None, None
    clause = query[marker.start():]
    matches = _longest_non_overlapping_matches(clause, OUTPUT_FIELDS)
    ordered = _dedupe([_normalize_output_field(field) for _, _, field in matches])
    output_format = "表格" if "表格" in clause else "列表" if "列表" in clause else None
    return ordered, output_format, (marker.start(), len(query))


def _extract_exclusions(query: str) -> tuple[list[dict[str, Any]], list[tuple[int, int]]]:
    target_pattern = "|".join(EXCLUSION_TARGETS)
    pattern = re.compile(rf"(?:不要|排除|剔除|去掉|去除|不含|不包括|非)\s*(?P<target>{target_pattern})", re.I)
    exclusions: list[dict[str, Any]] = []
    spans: list[tuple[int, int]] = []
    for match in pattern.finditer(query):
        raw_value = match.group("target")
        value = "ST" if raw_value.lower() == "st" else raw_value
        if value in [item["value"] for item in exclusions]:
            continue
        exclusions.append({
            "value": value,
            "category": "market" if value in {"北交所", "科创板", "创业板"} else "stock_status",
            "raw_text": match.group(0),
        })
        spans.append(match.span())
    return exclusions, spans


def _extract_market_scopes(query: str, exclusion_spans: list[tuple[int, int]]) -> tuple[list[str], list[tuple[int, int]]]:
    scopes: list[str] = []
    spans: list[tuple[int, int]] = []
    for start, end, value in _longest_non_overlapping_matches(query, DICT_PATTERNS["市场范围"]):
        if any(not (end <= excluded_start or start >= excluded_end) for excluded_start, excluded_end in exclusion_spans):
            continue
        scopes.append(value)
        spans.append((start, end))
    return _dedupe(scopes), spans


def _extract_conditions(query: str) -> tuple[list[dict[str, Any]], list[tuple[int, int]], list[str], bool]:
    conditions: list[dict[str, Any]] = []
    spans: list[tuple[int, int]] = []
    review_reasons: list[str] = []
    invalid_units = False

    range_pattern = re.compile(
        rf"(?P<time>{TIME_PATTERN})?(?P<metric>{METRIC_PATTERN})(?:在|为)?"
        rf"(?P<lower>\d+(?:\.\d+)?)(?P<lower_unit>{UNIT_PATTERN})?\s*(?:{RANGE_SEPARATOR})\s*"
        rf"(?P<upper>\d+(?:\.\d+)?)(?P<upper_unit>{UNIT_PATTERN})?",
        re.I,
    )
    occupied: list[tuple[int, int]] = []
    for match in range_pattern.finditer(query):
        lower_unit_raw = match.group("lower_unit")
        upper_unit_raw = match.group("upper_unit")
        if lower_unit_raw and upper_unit_raw and _normalize_unit(lower_unit_raw) != _normalize_unit(upper_unit_raw):
            invalid_units = True
            review_reasons.append(f"区间单位不一致:{match.group('metric')}")
        if _number(match.group("lower")) > _number(match.group("upper")):
            invalid_units = True
            review_reasons.append(f"区间下限大于上限:{match.group('metric')}")
        unit = _normalize_unit(upper_unit_raw or lower_unit_raw)
        condition = {
            "condition_id": f"C{len(conditions) + 1:03d}",
            "condition_type": "metric_range",
            "date": match.group("time") or None,
            "metric": match.group("metric"),
            "signal": None,
            "operator": "between_inclusive",
            "lower": _number(match.group("lower")),
            "upper": _number(match.group("upper")),
            "unit": unit,
            "raw_text": match.group(0),
            "normalized_text": "",
            "requires_definition": False,
        }
        condition["normalized_text"] = _condition_text(condition)
        conditions.append(condition)
        spans.append(match.span())
        occupied.append(match.span())

    scalar_pattern = re.compile(
        rf"(?P<time>{TIME_PATTERN})?(?P<metric>{METRIC_PATTERN})(?P<operator>不低于|不高于|不小于|不大于|"
        rf"大于等于|小于等于|不少于|不超过|高于|低于|超过|大于|小于|等于|为正|为负|以上|以下|>=|<=|>|<)?"
        rf"(?P<value>\d+(?:\.\d+)?)(?P<unit>{UNIT_PATTERN})?",
        re.I,
    )
    operator_map = {
        "不低于": "gte", "不小于": "gte", "大于等于": "gte", "不少于": "gte", "以上": "gte", ">=": "gte",
        "不高于": "lte", "不大于": "lte", "小于等于": "lte", "不超过": "lte", "以下": "lte", "<=": "lte",
        "高于": "gt", "超过": "gt", "大于": "gt", ">": "gt",
        "低于": "lt", "小于": "lt", "<": "lt", "等于": "eq",
    }
    for match in scalar_pattern.finditer(query):
        if any(not (match.end() <= start or match.start() >= end) for start, end in occupied):
            continue
        raw_operator = match.group("operator")
        condition = {
            "condition_id": f"C{len(conditions) + 1:03d}",
            "condition_type": "metric_threshold",
            "date": match.group("time") or None,
            "metric": match.group("metric"),
            "signal": None,
            "operator": operator_map.get(raw_operator or "", "eq"),
            "lower": _number(match.group("value")),
            "upper": None,
            "unit": _normalize_unit(match.group("unit")),
            "raw_text": match.group(0),
            "normalized_text": "",
            "requires_definition": False,
        }
        condition["normalized_text"] = _condition_text(condition)
        conditions.append(condition)
        spans.append(match.span())
        occupied.append(match.span())

    signal_pattern = re.compile(rf"(?P<date>{DATE_PATTERN})?(?P<signal>{'|'.join(SIGNALS)})", re.I)
    for match in signal_pattern.finditer(query):
        if any(not (match.end() <= start or match.start() >= end) for start, end in occupied):
            continue
        signal = match.group("signal")
        requires_definition = signal in AMBIGUOUS_SIGNALS
        condition = {
            "condition_id": f"C{len(conditions) + 1:03d}",
            "condition_type": "technical_signal",
            "date": match.group("date") or None,
            "metric": None,
            "signal": signal,
            "operator": "is",
            "lower": None,
            "upper": None,
            "unit": None,
            "raw_text": match.group(0),
            "normalized_text": "",
            "requires_definition": requires_definition,
        }
        condition["normalized_text"] = _condition_text(condition)
        conditions.append(condition)
        spans.append(match.span())
        occupied.append(match.span())
        if requires_definition:
            review_reasons.append(f"口径依赖:{signal}")

    conditions.sort(key=lambda item: query.find(item["raw_text"]))
    for index, condition in enumerate(conditions, 1):
        condition["condition_id"] = f"C{index:03d}"
    return conditions, spans, _dedupe(review_reasons), invalid_units


def _condition_text(condition: dict[str, Any]) -> str:
    prefix = condition.get("date") or ""
    if condition["condition_type"] == "technical_signal":
        return prefix + "呈" + str(condition["signal"])
    metric = str(condition["metric"])
    if condition["operator"] == "between_inclusive":
        lower = _display_bound(condition["lower"], condition["unit"])
        upper = _display_bound(condition["upper"], condition["unit"])
        return f"{prefix}{metric}在{lower}至{upper}之间"
    relation = {"gt": "大于", "gte": "不低于", "lt": "小于", "lte": "不高于", "eq": "等于"}.get(condition["operator"], "等于")
    return f"{prefix}{metric}{relation}{_display_bound(condition['lower'], condition['unit'])}"


def _infer_action(query: str, unique_dates: list[str]) -> str:
    if "回测" in query:
        return "回测"
    if any(word in query for word in ["买入", "卖出", "止盈", "止损", "建仓", "清仓"]):
        return "交易策略"
    if len(unique_dates) >= 2 and any(word in query for word in ["比较", "对比", "分别"]):
        return "比较"
    if any(word in query for word in ["统计", "计算", "平均", "总和"]):
        return "统计"
    if any(word in query for word in ["排名", "排序", "前10", "前20", "最高", "最低"]):
        return "排序"
    return "筛选"


def _infer_target(query: str) -> str:
    if "行业" in query and "股票" not in query and "个股" not in query:
        return "行业"
    if "指数" in query and "股票" not in query and "个股" not in query:
        return "指数"
    return "股票"


def _residual_text(query: str, spans: list[tuple[int, int]], action: str, target: str) -> str:
    chars = list(query)
    for start, end in spans:
        chars[start:end] = " " * (end - start)
    residual = "".join(chars)
    boilerplate = [
        "请问", "请", "帮我", "麻烦", "筛选", "选股条件", "选股", "找出", "列出", "哪些", "有哪些", "比较", "对比",
        "股票", "个股", "A股", "沪深A股", "行业", "指数", "的", "满足", "同时", "并且", "且", "和", "与", "或",
    ]
    for token in sorted(boilerplate + [action, target], key=len, reverse=True):
        residual = residual.replace(token, "")
    residual = re.sub(r"[，,。；;：:、？?！!\s]", "", residual)
    return residual


def _join_chinese(values: list[str]) -> str:
    if len(values) <= 1:
        return "".join(values)
    return "、".join(values[:-1]) + "和" + values[-1]


def _build_normalized_query(
    raw_query: str,
    action: str,
    target: str,
    conditions: list[dict[str, Any]],
    exclusions: list[dict[str, Any]],
    market_scopes: list[str],
    requested_fields: list[str],
    output_format: str | None,
    can_rebuild: bool,
) -> str:
    if action != "筛选" or not conditions or not can_rebuild:
        return raw_query.rstrip("。？?!！") + "。"
    rendered_conditions: list[str] = []
    seen_dates: set[str] = set()
    for condition in conditions:
        text = condition["normalized_text"]
        date = condition.get("date")
        if date and date in seen_dates and text.startswith(date):
            text = text[len(date):]
        if date:
            seen_dates.add(date)
        rendered_conditions.append(text)
    body = "、".join(rendered_conditions)
    sentence = f"筛选{body}"
    if exclusions:
        sentence += "，且排除" + _join_chinese([item["value"] for item in exclusions])
    target_text = _join_chinese(market_scopes) if market_scopes else target
    sentence += f"的{target_text}"
    if requested_fields:
        sentence += "，并"
        if output_format:
            sentence += f"以{output_format}"
        sentence += "输出" + _join_chinese(requested_fields)
    return sentence + "。"


def normalize_query(raw_query: str, query_id: str) -> dict[str, Any]:
    original_query = str(raw_query or "")
    query = re.sub(r"\s+", "", original_query)
    requested_fields, output_format, output_span = _extract_output_fields(query)
    exclusions, exclusion_spans = _extract_exclusions(query)
    market_scopes, market_scope_spans = _extract_market_scopes(query, exclusion_spans)
    condition_source = query[:output_span[0]] if output_span else query
    conditions, condition_spans, condition_reasons, invalid_units = _extract_conditions(condition_source)
    unique_dates = _dedupe([condition["date"] for condition in conditions if condition.get("date")])
    for found in re.finditer(DATE_PATTERN, condition_source):
        if found.group(0) not in unique_dates:
            unique_dates.append(found.group(0))
    action = _infer_action(query, unique_dates)
    target = _infer_target(query)

    spans = condition_spans + exclusion_spans + market_scope_spans + ([output_span] if output_span else [])
    residual = _residual_text(query, spans, action, target)
    review_reasons = list(condition_reasons)
    if residual:
        review_reasons.append("存在未结构化条件")
    if action == "筛选" and not conditions and not exclusions:
        review_reasons.append("未识别到可执行筛选条件")
    elif action in {"统计", "排序", "比较"} and not conditions:
        review_reasons.append("未识别到可执行条件或计算对象")

    if invalid_units:
        status = "拒绝"
    elif review_reasons:
        status = "待审核"
    else:
        status = "通过"

    if requested_fields:
        default_fields: list[str] = []
        output_source = "user_explicit"
    else:
        default_fields = ["股票代码", "股票简称"] if target == "股票" and action == "筛选" else []
        output_source = "system_default" if default_fields else "unspecified"
    result_metrics = [field for field in requested_fields if field not in {"股票代码", "股票简称"}]

    actions: list[dict[str, Any]] = []
    if not re.search(r"筛选|选股|找出|哪些|有哪些", query) and action == "筛选":
        actions.append({"type": "infer_action", "value": "筛选", "source": "system_inference", "confidence": 0.99})
    if not re.search(r"股票|个股|A股", query) and target == "股票":
        actions.append({"type": "infer_target_entity", "value": "股票", "source": "system_inference", "confidence": 0.98})
    if default_fields:
        actions.append({"type": "default_output_fields", "value": default_fields, "source": "system_default", "confidence": 1.0})

    normalized_query = _build_normalized_query(
        query, action, target, conditions, exclusions, market_scopes, requested_fields, output_format, not residual and not invalid_units
    )
    return {
        "query_id": query_id,
        "raw_query": original_query,
        "normalized_query": normalized_query,
        "task_action": action,
        "target_entity": target,
        "conditions": conditions,
        "exclusions": exclusions,
        "market_scopes": market_scopes,
        "requested_output_fields": requested_fields,
        "default_output_fields": default_fields,
        "result_metrics": result_metrics,
        "output_field_source": output_source,
        "output_format": output_format,
        "unique_dates": unique_dates,
        "normalization_actions": actions,
        "normalization_status": status,
        "review_reasons": _dedupe(review_reasons),
        "unparsed_text": residual,
    }
