from __future__ import annotations

from collections import defaultdict
from typing import Any

from .config import CATEGORY_NAME


def make_template_key(action_type: str, signature: list[str], row_risk: str) -> str:
    return action_type + "|" + ",".join(signature) + "|" + row_risk


def semantic_template(action: str, slots: list[str]) -> str:
    slot_text = "、".join(slots)
    if action == "历史回测":
        return "按真实策略条件进行历史回测并计算结果"
    if action == "交易策略计算":
        return "按买卖、止盈止损规则计算交易策略条件"
    if action == "指标排序":
        return f"根据{slot_text or '指标'}筛选并排序股票"
    if action == "多日期对比":
        return "比较多个日期下的股票条件或指标状态"
    if action == "输出格式约束":
        return "按查询条件取数并以指定字段或格式输出"
    if action == "多条件筛选":
        return f"按{slot_text or '多个条件'}筛选股票"
    return "复杂取数计算查询"


def _allowed_augmentations(action: str, risk: str, support_count: int) -> list[str]:
    allowed = ["paraphrase_same_slots"]
    if risk == "low":
        allowed.extend(["slot_substitution", "time_perturbation", "output_format_expansion"])
        if support_count >= 1:
            allowed.append("condition_composition")
    elif risk == "medium":
        allowed.append("condition_composition")
    return allowed


def build_template_library(parsed: list[dict[str, Any]]) -> list[dict[str, Any]]:
    groups: dict[tuple[str, tuple[str, ...], str], list[dict[str, Any]]] = defaultdict(list)
    for record in parsed:
        if record["source_query"]:
            key = (record["action_type"], tuple(record["slot_signature"]), record["risk_level"])
            groups[key].append(record)

    ordered_groups = sorted(
        groups.items(),
        key=lambda item: (-len(item[1]), item[0][0], item[0][1], item[0][2]),
    )
    templates: list[dict[str, Any]] = []
    for index, ((action, signature, risk), rows) in enumerate(ordered_groups, 1):
        stable_rows = sorted(rows, key=lambda row: (row["skeleton_norm"], row["source_query_id"]))
        examples = [row["working_query"] for row in stable_rows[:3]]
        required = list(signature)
        templates.append(
            {
                "template_id": f"T{index:04d}",
                "task_type": CATEGORY_NAME,
                "sub_task_type": action,
                "skeleton": stable_rows[0]["skeleton"],
                "semantic_template": semantic_template(action, required),
                "required_slots": required,
                "optional_slots": [],
                "support_count": len(rows),
                "example_queries": examples,
                "allowed_augmentation_types": _allowed_augmentations(action, risk, len(rows)),
                "risk_level": risk,
                "_template_key": make_template_key(action, required, risk),
            }
        )
    return templates
