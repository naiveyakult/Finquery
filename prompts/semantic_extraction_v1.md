# 金融问题执行语义抽取 v1

输入是一批真实金融用户问题和确定性规则生成的 AST 草稿。逐条修正草稿并只输出 JSONL。

要求：

1. 保留用户表达的全部任务、条件、逻辑、时间作用域、单位、排序、计算和输出要求。
2. 不补充用户未要求的业务指标或默认输出字段。
3. `all`、`any`、`not` 分别表达 AND、OR、NOT；不得用文本替代可结构化逻辑。
4. 每个 predicate 必须带原文 `evidence_text` 和零起始、左闭右开的 `evidence_span`。
5. “多头排列”“趋势向上”等无统一口径的术语使用 `opaque_predicate`，设置 `definition_required=true`。
6. 无法可靠结构化的原文保留在 `unmapped_fragments`，不得删除。
7. 完成第一遍后将 `annotation_source` 改为 `codex`，并将 `review_pass_1` 设置为 `accepted` 或 `needs_review`。
