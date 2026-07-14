from __future__ import annotations

import re
from difflib import SequenceMatcher
from typing import Any

from .config import COMPLEX_PATTERN, HIGH_RISK_PATTERN, INVESTMENT_ADVICE_PATTERN
from .slots import clean_query, identify_slots
from .normalization import normalize_query


PERCENT_METRICS = ("换手率", "涨跌幅", "涨幅", "跌幅", "ROE", "毛利率", "净利率", "资产负债率", "振幅")
MONEY_METRICS = ("成交额", "成交金额", "流通市值", "总市值", "市值", "股价", "收盘价", "开盘价", "最高价", "最低价", "封单额")
RATIO_METRICS = ("量比", "PE", "PB", "市盈率", "控盘度")
TECHNICAL_METRICS = ("MACD", "KDJ", "RSI", "BIAS", "MA5", "MA10", "MA20", "MA60")


def threshold_unit(value: str) -> str:
    if "%" in value or "％" in value:
        return "percent"
    if "元" in value or "亿" in value or "万" in value:
        return "amount"
    if "倍" in value:
        return "multiple"
    if "只" in value:
        return "count"
    return "number"


def metric_unit_ok(metric: str | None, threshold: str | None) -> bool:
    if not metric or not threshold:
        return True
    unit = threshold_unit(threshold)
    if any(name in metric for name in PERCENT_METRICS) and unit in {"amount", "count"}:
        return False
    if any(name in metric for name in MONEY_METRICS) and unit in {"percent", "multiple", "count"}:
        return False
    if any(name in metric for name in RATIO_METRICS) and unit in {"amount", "count"}:
        return False
    return True


def _slot_map(slots: list[Any]) -> dict[str, list[str]]:
    result: dict[str, list[str]] = {}
    for slot in slots:
        result.setdefault(slot.slot_type, []).append(slot.normalized_value)
    return result


def _has_invalid_numeric_range(text: str) -> bool:
    without_dates = re.sub(r"\d{4}[-/.]\d{1,2}[-/.]\d{1,2}", "", text)
    for match in re.finditer(
        r"(\d+(?:\.\d+)?)\s*(?:%|％|亿元|亿|万元|万|元|倍|只)?\s*(?:-|－|~|至)\s*(\d+(?:\.\d+)?)",
        without_dates,
    ):
        if float(match.group(1)) > float(match.group(2)):
            return True
    return False


def _has_metric_unit_mismatch(text: str) -> bool:
    clauses = re.split(r"(?:并且|同时|或者|且|或)|[，,；;。]", text)
    for clause in clauses:
        slots = identify_slots(clause)
        metrics = [slot for slot in slots if slot.slot_type == "指标"]
        thresholds = [slot for slot in slots if slot.slot_type == "阈值"]
        for threshold in thresholds:
            preceding = [metric for metric in metrics if metric.end <= threshold.start]
            metric = max(preceding, key=lambda item: item.end, default=None)
            if metric is None and metrics:
                metric = min(metrics, key=lambda item: abs(item.start - threshold.end))
            if metric is not None and not metric_unit_ok(metric.normalized_value, threshold.normalized_value):
                return True
    return False


def _has_indicator_context_mismatch(text: str, slots: list[Any]) -> bool:
    if not re.search(r"零轴|金叉|死叉|上穿|下穿|多头排列|空头排列", text, re.I):
        return False
    metrics = [slot.normalized_value for slot in slots if slot.slot_type == "指标"]
    incompatible = [metric for metric in metrics if metric not in TECHNICAL_METRICS and metric not in {"放量", "缩量"}]
    return any(re.search(re.escape(metric) + r".{0,4}(?:零轴|金叉|死叉|上穿|下穿)", text, re.I) for metric in incompatible)


def evaluate_candidate(row: dict[str, Any], seen_synthetic: set[str]) -> dict[str, Any]:
    source = clean_query(row["source_query"])
    synthetic = clean_query(row["synthetic_query"])
    reasons: list[str] = []

    if synthetic == source:
        reasons.append("same_as_source_query")
    if synthetic in seen_synthetic:
        reasons.append("duplicate_synthetic_query")
    if "{" in synthetic or "}" in synthetic:
        reasons.append("unfilled_slot_marker")
    if len(synthetic) < 6:
        reasons.append("too_short")
    if re.search(r"(?<!\d)0\s*只(?:股票|个股)", synthetic):
        reasons.append("non_positive_result_count")
    if _has_invalid_numeric_range(synthetic):
        reasons.append("invalid_numeric_range")

    advice = bool(INVESTMENT_ADVICE_PATTERN.search(synthetic))
    if advice:
        reasons.append("investment_advice_or_prediction")

    new_slots = identify_slots(synthetic)
    synthetic_semantics = normalize_query(synthetic, row["source_query_id"])
    if synthetic_semantics["normalization_status"] == "拒绝":
        reasons.append("synthetic_semantics_rejected")
    if _has_metric_unit_mismatch(synthetic):
        reasons.append("metric_threshold_unit_mismatch")
    if _has_indicator_context_mismatch(synthetic, new_slots):
        reasons.append("indicator_context_mismatch")

    similarity = SequenceMatcher(None, source, synthetic).ratio()
    novelty = max(0.0, min(1.0, 1.0 - similarity))
    if similarity >= 0.94:
        reasons.append("low_value_too_similar_to_source")
    if similarity <= 0.18:
        reasons.append("semantic_drift_too_dissimilar_to_source")

    slot_consistency = "{" not in synthetic and "}" not in synthetic and bool(new_slots)
    if not slot_consistency:
        reasons.append("slot_consistency_failed")
    category_consistency = bool(COMPLEX_PATTERN.search(synthetic)) and not advice
    if not category_consistency:
        reasons.append("category_consistency_low")

    risk = row.get("risk_level", "low")
    if HIGH_RISK_PATTERN.search(synthetic) or row["augmentation_type"] == "complexity_increase" or advice:
        risk = "high"
    elif row["augmentation_type"] == "condition_composition" and risk == "low":
        risk = "medium"
    elif synthetic_semantics["normalization_status"] == "待审核" and risk == "low":
        risk = "medium"

    unique_reasons = sorted(set(reasons))
    validity = 1.0
    validity -= 0.25 if not category_consistency else 0.0
    validity -= 0.20 if not slot_consistency else 0.0
    validity -= 0.20 if any(reason in unique_reasons for reason in [
        "same_as_source_query", "duplicate_synthetic_query", "metric_threshold_unit_mismatch", "investment_advice_or_prediction"
    ]) else 0.0
    validity -= 0.15 if similarity >= 0.94 or similarity <= 0.18 else 0.0
    validity -= 0.10 if "non_positive_result_count" in unique_reasons else 0.0
    validity -= 0.10 if risk == "medium" else 0.15 if risk == "high" else 0.0

    return {
        **row,
        "synthetic_query": synthetic,
        "slots": _slot_map(new_slots),
        "validity_score": round(max(0.0, validity), 3),
        "novelty_score": round(novelty, 3),
        "similarity_to_source": round(similarity, 3),
        "slot_consistency": slot_consistency,
        "category_consistency": category_consistency,
        "risk_level": risk,
        "need_human_review": risk in {"medium", "high"},
        "is_valid": not unique_reasons,
        "reject_reasons": unique_reasons,
        "synthetic_semantics": synthetic_semantics,
        "conditions": synthetic_semantics["conditions"],
        "exclusions": synthetic_semantics["exclusions"],
        "market_scopes": synthetic_semantics["market_scopes"],
    }


def public_row(row: dict[str, Any], synthetic_id: str) -> dict[str, Any]:
    return {
        "synthetic_id": synthetic_id,
        "source_query_id": row["source_query_id"],
        "source_query": row["source_query"],
        "normalized_query": row.get("normalized_query", row["source_query"]),
        "synthetic_query": row["synthetic_query"],
        "category_id": row["category_id"],
        "category_name": row["category_name"],
        "template_id": row["template_id"],
        "skeleton": row["skeleton"],
        "slots": row["slots"],
        "augmentation_type": row["augmentation_type"],
        "slot_value_source": row.get("slot_value_source", {}),
        "validity_score": row["validity_score"],
        "novelty_score": row["novelty_score"],
        "risk_level": row["risk_level"],
        "need_human_review": row["need_human_review"],
        "reject_reasons": row["reject_reasons"],
        "slot_value_provenance": row.get("slot_value_provenance", {}),
        "normalization_status": row.get("normalization_status", "通过"),
        "normalization_review_reasons": row.get("normalization_review_reasons", []),
        "requested_output_fields": row.get("requested_output_fields", []),
        "default_output_fields": row.get("default_output_fields", []),
        "result_metrics": row.get("result_metrics", []),
        "output_field_source": row.get("output_field_source", "unspecified"),
        "conditions": row.get("conditions", []),
        "exclusions": row.get("exclusions", []),
        "market_scopes": row.get("market_scopes", []),
        "source_semantics": row.get("source_semantics", {}),
        "synthetic_semantics": row.get("synthetic_semantics", {}),
    }
