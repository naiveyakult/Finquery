# 问财复杂取数受控数据增强

这是一个纯本地、确定性、可追溯的数据增强工程。它从真实的 `01 复杂取数计算类` query 中识别槽位，构建模板和值池，再执行受控增强和质量分层。运行过程不访问网络、不调用模型，也不会修改输入文件。

## 流程

```text
JSONL 校验
  -> 问题标准化与条件拆解
  -> 槽位识别与去词面化
  -> 动作类型 + 槽位签名 + 风险层级模板归并
  -> 真实槽位值池和条件共现片段
  -> 五类受控增强
  -> 去重、相似度、类别、槽位和单位校验
  -> 高置信 / 待审核 / 拒绝三层输出
```

五类增强分别为：同槽位改写、槽位替换、时间扰动、输出格式扩展和条件组合。条件组合至少为中风险；会擅自增加新指标或排序动作的旧“难度增强”已移除。

## 运行

```bash
python3 prototype_data_augmentation.py \
  --input "$HOME/Downloads/iwencai_category_01_complex_retrieval_calculation.jsonl" \
  --output-dir outputs \
  --seed 20260710
```

也可以使用模块入口：

```bash
python3 -m iwencai_augmentation --input INPUT.jsonl --output-dir outputs --seed 20260710
```

安装工程后可使用 `iwencai-augment` 命令。所有入口共享 `--input`、`--output-dir`、`--seed` 三个参数。相同输入与种子会产生字节级一致的结果。

## 输出

`outputs/` 先在同一文件系统完整暂存并同步落盘，再整体替换。普通 Python 异常会回滚；若进程在目录切换瞬间被强制终止，下一次运行会自动恢复最近的完整备份。目录包含：

- `data_profile.md`：数据规模、长度、多轮和确定性抽样。
- `normalized_queries.jsonl`：原文、规范问句、结构化条件、排除项、结果字段来源和审核状态。
- `template_library.jsonl`：候选模板、槽位和风险信息。
- `slot_value_pools.json`：真实槽位值及来源 query ID。
- `synthetic_high_confidence.jsonl`：低风险训练候选。
- `synthetic_need_review.jsonl`：需要人工审核的中高风险候选。
- `synthetic_rejected.jsonl`：拒绝样本及原因。
- `augmentation_report.md`：计数、质量指标和三组抽查样例。
- `run_summary.json`：本次确定性运行参数和结果计数。

标准化层只补全隐含的筛选动作、目标实体和最小身份字段。未指定返回字段时，默认字段为“股票代码、股票简称”；量比、换手率等筛选条件指标不会自动成为结果指标。存在未结构化条件或“多头排列”等口径依赖时，样本进入待审核；确定性的单位冲突进入拒绝。

审核工作簿以 `normalized_queries.jsonl` 为唯一数据源生成：

```bash
node scripts/build_normalized_review.mjs \
  outputs/normalized_queries.jsonl \
  outputs/normalization_review/normalized_query_review.xlsx
```

工作簿包含“问题审核”“条件明细”“字段说明”三张表。工作簿构建依赖 `@oai/artifact-tool`；标准化和增强主流程仍只依赖 Python 标准库。

每个合成样本都有全局唯一 `synthetic_id`，并保留原 query、模板、骨架、槽位、增强类型和槽位值来源。

## 测试

测试只依赖 Python 标准库：

```bash
python3 -m compileall iwencai_augmentation tests
python3 -m unittest discover -s tests -v
python3 prototype_data_augmentation.py --help
```

测试覆盖问题标准化、市场范围守恒、同日去重、条件与结果指标分离、默认字段来源、槽位最长匹配、重复槽位编号、别名归一化、模板归并、值池溯源、五类增强、金融单位冲突、投资建议过滤、跨输出 ID 唯一性和双次运行哈希一致性。

## 边界

当前版本是规则优先的半自动生成器。股票名称、行业概念和复杂公式的识别仍可能漏召回；回测、交易策略、超长混合任务和条件组合必须保留人工审核环节。
