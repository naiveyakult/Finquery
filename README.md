# 金融用户问题双层模板构建

本项目从真实的 `01 复杂取数计算类` 问题构建两层可追溯数据：

1. 规范执行语义 AST：表达任务、对象、布尔条件、时间作用域、单位、排序、计算和输出。
2. 高可读文本：从 AST 生成规范、简洁、口语三种槽位模板及自然问句。

执行语义是唯一事实来源。所有文本候选都要重新解析并与代表 AST 比较；不等价结果进入人工审核。程序不调用模型接口，Codex 通过版本化 Prompt 编辑离线批次，本地代码负责校验、归并和发布。

## 双层流程

```text
原始 JSONL
  -> prepare：创建每批 50 条的源问题和 AST 草稿
  -> Codex 第一遍抽取 + 独立第二遍复核
  -> validate-semantics：Schema、证据位置、ID 和完整性校验
  -> build-templates：按 AST 拓扑归并并生成三种文本
  -> Codex 可读性复核
  -> finalize：反向 AST 等价校验、JSONL 与 Excel 发布
```

规则解析器只生成可编辑草稿并执行确定性检查，不再被视为开放域金融语义的最终标注器。“多头排列”“趋势向上”等口径依赖表达保留为 `opaque_predicate`，不会自动补充定义。

## 运行

先做 200 条分层校准：

```bash
python3 -m iwencai_augmentation prepare \
  --input "$HOME/Downloads/iwencai_category_01_complex_retrieval_calculation.jsonl" \
  --run-dir .local/semantic-pilot \
  --sample-size 200 \
  --batch-size 50
```

`prepare` 会同时创建：

- `source_batches/`：只含本批源问题和追溯字段。
- `semantic_batches/`：确定性 AST 草稿，供 Codex 按 `prompts/` 修正。
- `prompts/`：抽取、独立复核和可读文本生成规范。
- `run_manifest.json`：输入哈希、Schema、Prompt 和批次版本。

完成两遍语义检查后继续：

```bash
python3 -m iwencai_augmentation validate-semantics --run-dir .local/semantic-pilot
python3 -m iwencai_augmentation build-templates --run-dir .local/semantic-pilot --batch-size 50
python3 -m iwencai_augmentation finalize \
  --run-dir .local/semantic-pilot \
  --output-dir outputs/semantic-v1-pilot
```

全量运行时去掉 `--sample-size`，使用新的工作目录和输出目录。所有阶段支持保留已完成批次；需要重建时仅在 `prepare` 增加 `--overwrite`。

Excel 由 Codex 工作区提供的 `@oai/artifact-tool` 构建。普通 Python 环境没有该依赖时，可先使用 `finalize --no-workbook` 生成全部 JSONL，再在 Codex 工作区补建审核工作簿。

## 输出

- `semantic_records.jsonl`：每条问题的执行语义、证据、歧义和审核状态。
- `semantic_review.jsonl`：未完成双审、存在歧义、残留或校验错误的问题。
- `template_library.jsonl`：稳定模板 ID、AST 模板、槽位、三种可读模板和来源。
- `generated_queries.jsonl`：使用代表样本原值生成的三种自然问句及反向校验。
- `template_review.xlsx`：统计概览、问题语义、模板、问句、条件明细和字段说明。
- `run_manifest.json`：输入哈希及各层数量对账。

未明确要求返回字段时，双层流程保持 `projection=[]`，不会自动补充股票代码、股票简称或其他业务指标。所有模板初始状态均为 `pending`；人工标记 `approved` 前不得进入批准集。

## AST 与模板归并

- `all / any / not` 分别表示 AND、OR、NOT。
- 每个 predicate 保存原文 `evidence_text` 和左闭右开的 `evidence_span`。
- AND/OR 子节点按结构规范化，因此语序变化不会产生新模板。
- 条件数量、节点类型、运算符、否定和时间类型不同会产生不同模板。
- 日期、指标、上下限、单位、形态、排除项和目标实体均可槽位化。
- 相同日期等重复语义值复用同一个槽位。
- `template_id` 来自 AST 结构哈希，相同输入可稳定复现。

## 测试

```bash
python3 -m compileall -q iwencai_augmentation tests
python3 -m unittest discover -s tests -v
python3 -m iwencai_augmentation prepare --help
```

测试覆盖用户示例、AND/OR/NOT、共享日期、歧义谓词、证据位置、AST 规范化、模板结构归并、槽位完整性、生成文本篡改检测、批次缺失/重复及确定性发布。

## 兼容入口

旧的规则版受控增强入口仍可使用：

```bash
python3 prototype_data_augmentation.py --input INPUT.jsonl --output-dir outputs --seed 20260710
```

该入口仅为兼容已有结果；新的模板数据应使用四阶段双层流程。
