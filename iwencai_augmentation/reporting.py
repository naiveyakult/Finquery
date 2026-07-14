from __future__ import annotations

import json
import random
import statistics
from collections import Counter
from pathlib import Path
from typing import Any

from .config import CATEGORY_ID, CATEGORY_NAME
from .slots import clean_query


def profile_data(rows: list[dict[str, Any]], parsed: list[dict[str, Any]], seed: int) -> dict[str, Any]:
    lengths = [int(row.get("l") or len(clean_query(row.get("q")))) for row in rows]
    total = len(rows)
    categories = Counter((str(row.get("c")), str(row.get("n"))) for row in rows)
    multi_turn = sum(bool(row.get("m")) for row in rows)
    over_120 = sum(length >= 120 for length in lengths)
    rng = random.Random(seed)
    sample_indexes = sorted(rng.sample(range(total), min(30, total)))
    samples = [parsed[index] for index in sample_indexes]
    suitability: Counter[str] = Counter()
    for record in parsed:
        query = record["source_query"]
        slot_types = {slot["type"] for slot in record["slots"]}
        if record["risk_level"] == "high":
            suitability["不适合增强"] += 1
        if record["risk_level"] in {"low", "medium"}:
            suitability["同义改写"] += 1
        if slot_types & {"指标", "阈值", "市场范围", "行业板块"}:
            suitability["槽位替换"] += 1
        if slot_types & {"时间点", "时间范围"}:
            suitability["时间扰动"] += 1
        if "指标" in slot_types:
            suitability["指标替换"] += 1
        if record["risk_level"] == "low" and any(word in query for word in ["筛选", "哪些", "有哪些", "选股"]):
            suitability["条件组合"] += 1
            suitability["输出格式变化"] += 1
    return {
        "total": total,
        "categories": categories,
        "all_category_01_complex": all(
            str(row.get("c")) == CATEGORY_ID and str(row.get("n")) == CATEGORY_NAME for row in rows
        ),
        "lengths": lengths,
        "multi_turn_count": multi_turn,
        "multi_turn_ratio": multi_turn / total,
        "over_120_count": over_120,
        "over_120_ratio": over_120 / total,
        "samples": samples,
        "suitability": suitability,
    }


def write_profile(path: Path, profile: dict[str, Any]) -> None:
    lengths = profile["lengths"]
    quartiles = statistics.quantiles(lengths, n=4) if len(lengths) >= 4 else [0.0, 0.0, 0.0]
    lines = [
        "# 数据体检",
        "",
        f"- 总样本数：{profile['total']}",
        f"- 是否全部属于 `01 复杂取数计算类`：{'是' if profile['all_category_01_complex'] else '否'}",
        (
            f"- 长度分布：min={min(lengths)}, p25={quartiles[0]:.1f}, "
            f"median={statistics.median(lengths):.1f}, p75={quartiles[2]:.1f}, "
            f"max={max(lengths)}, mean={statistics.mean(lengths):.1f}"
        ),
        f"- 多轮样本：{profile['multi_turn_count']}（{profile['multi_turn_ratio']:.2%}）",
        f"- 超长 query（l>=120）：{profile['over_120_count']}（{profile['over_120_ratio']:.2%}）",
        "",
        "## 类别分布",
        "",
    ]
    for (category_id, name), count in profile["categories"].most_common():
        lines.append(f"- {category_id} {name}: {count}")
    lines.extend(["", "## 增强方式适配初判", ""])
    for name, count in profile["suitability"].most_common():
        lines.append(f"- {name}: {count}")
    lines.extend(["", f"## 确定性抽样 {len(profile['samples'])} 条", ""])
    for index, record in enumerate(profile["samples"], 1):
        lines.append(f"{index}. {record['source_query']}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _append_examples(lines: list[str], rows: list[dict[str, Any]], include_reasons: bool = False) -> None:
    for index, row in enumerate(rows[:20], 1):
        line = f"{index}. [{row['augmentation_type']}] {row['synthetic_query']}"
        if include_reasons:
            line += f"；reject_reasons={json.dumps(row['reject_reasons'], ensure_ascii=False)}"
        lines.append(line)


def write_report(
    path: Path,
    profile: dict[str, Any],
    templates: list[dict[str, Any]],
    pools: dict[str, Any],
    evaluated: list[dict[str, Any]],
    high: list[dict[str, Any]],
    review: list[dict[str, Any]],
    rejected: list[dict[str, Any]],
) -> None:
    generation_counts = Counter(row["augmentation_type"] for row in evaluated)
    passed = high + review
    pool_sizes = {name: len(values) for name, values in pools.items() if not name.startswith("_")}
    duplicate_rejects = sum(
        "duplicate_synthetic_query" in row["reject_reasons"] or "same_as_source_query" in row["reject_reasons"]
        for row in rejected
    )
    total = len(evaluated)
    average_novelty = statistics.mean(row["novelty_score"] for row in passed) if passed else 0.0
    average_validity = statistics.mean(row["validity_score"] for row in passed) if passed else 0.0
    usable_templates = sum(template["risk_level"] in {"low", "medium"} for template in templates)
    lines = [
        "# 数据增强评估报告",
        "",
        "## 指标汇总",
        "",
        f"- 原始数据规模：{profile['total']}",
        f"- 成功抽取的模板数量：{len(templates)}",
        f"- 可用于增强的模板数量：{usable_templates}",
        f"- 槽位值池规模：{json.dumps(pool_sizes, ensure_ascii=False, sort_keys=True)}",
        f"- 生成总数：{total}",
        f"- 通过过滤数量：{len(passed)}",
        f"- 被拒绝数量：{len(rejected)}",
        f"- 高置信增强集数量：{len(high)}",
        f"- 待审核增强集数量：{len(review)}",
        f"- 去重相关拒绝率：{duplicate_rejects / total:.2%}" if total else "- 去重相关拒绝率：0.00%",
        f"- 平均 novelty_score：{average_novelty:.3f}",
        f"- 平均 validity_score：{average_validity:.3f}",
        "",
        "## 每种增强方式生成数量",
        "",
    ]
    for augmentation_type, count in generation_counts.most_common():
        lines.append(f"- {augmentation_type}: {count}")
    lines.extend(["", "## 人工抽查样例：高置信", ""])
    _append_examples(lines, high)
    lines.extend(["", "## 人工抽查样例：待审核", ""])
    _append_examples(lines, review)
    lines.extend(["", "## 人工抽查样例：被拒绝", ""])
    _append_examples(lines, rejected, include_reasons=True)
    lines.extend(
        [
            "",
            "## 最终结论",
            "",
            "结论：部分可行",
            "",
            "理由：",
            "1. 最稳的是同槽位表述改写、时间扰动和低风险槽位替换，且所有替换值可追溯到真实数据。",
            "2. 风险最高的是条件组合、交易策略和复杂回测，因此不会进入高置信集。",
            "3. 最适合增强的是多条件筛选、指标排序、单一时间窗口行情筛选和明确阈值选股。",
            "4. 不适合自动增强的是复杂回测、买卖策略、超长多日期混合任务和投资建议类表达。",
            "5. 当前瓶颈仍是规则槽位识别、股票名称边界、金融指标别名和更细的指标单位约束。",
            "6. 建议采用半自动增强加人工审核，而不是让 medium/high risk 样本直接进入训练集。",
            "",
            "下一步建议：",
            "1. 补充股票简称、行业概念、技术指标别名和财务指标词典。",
            "2. 补充交易日合法性、日期滚动以及指标-单位-比较关系三元校验。",
            "3. 人工审核回测、交易策略、超长模板和条件组合模板。",
            "4. 后续可在规则抽取后接入受约束的 NER/LLM JSON 标注，但仍由模板白名单驱动生成。",
        ]
    )
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
