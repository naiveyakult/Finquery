import fs from "node:fs/promises";
import path from "node:path";
import { SpreadsheetFile, Workbook } from "@oai/artifact-tool";


const [inputDirArg, previewDirArg] = process.argv.slice(2);
if (!inputDirArg) {
  throw new Error("用法: node build_template_review.mjs FINAL_OUTPUT_DIR [PREVIEW_DIR]");
}
const inputDir = path.resolve(inputDirArg);
const outputPath = path.join(inputDir, "template_review.xlsx");

async function readJsonl(name) {
  const text = await fs.readFile(path.join(inputDir, name), "utf8");
  return text.split(/\r?\n/).filter(Boolean).map((line, index) => {
    try {
      return JSON.parse(line);
    } catch (error) {
      throw new Error(`${name} 第 ${index + 1} 行无效: ${error.message}`);
    }
  });
}

const [semantics, templates, generated] = await Promise.all([
  readJsonl("semantic_records.jsonl"),
  readJsonl("template_library.jsonl"),
  readJsonl("generated_queries.jsonl"),
]);
const manifest = JSON.parse(await fs.readFile(path.join(inputDir, "run_manifest.json"), "utf8"));
const compact = (value) => JSON.stringify(value ?? null);
const join = (values) => Array.isArray(values) ? values.join("、") : "";

function walk(node, pathText = "where", context = "") {
  if (!node) return [];
  if (node.node_type === "predicate") return [[pathText, context, node]];
  if (node.node_type === "not") return walk(node.child, `${pathText}.child`, context ? `${context}>NOT` : "NOT");
  const next = context ? `${context}>${node.node_type.toUpperCase()}` : node.node_type.toUpperCase();
  return (node.children || []).flatMap((child, index) => walk(child, `${pathText}.children[${index}]`, next));
}

const semanticRows = semantics.map((row) => [
  row.query_id,
  row.raw_query,
  row.operation,
  row.target?.entity_type || "",
  join(row.target?.market_scope),
  walk(row.where).length,
  join(row.ambiguities),
  join(row.unmapped_fragments),
  row.review_pass_1 || "",
  row.review_pass_2 || "",
  row.validation_status || "",
  join(row.validation_errors),
  compact({ operation: row.operation, target: row.target, where: row.where, projection: row.projection, order_by: row.order_by, limit: row.limit }),
]);

const conditionRows = [];
for (const row of semantics) {
  for (const [nodePath, context, node] of walk(row.where)) {
    const range = node.range || {};
    const rhs = node.rhs || {};
    conditionRows.push([
      row.query_id,
      nodePath,
      context,
      node.predicate_type || "",
      node.time_scope?.value || "",
      node.lhs?.name || "",
      node.operator || "",
      range.lower ?? rhs.value ?? "",
      range.upper ?? "",
      range.unit || rhs.unit || "",
      node.value || node.text || "",
      Boolean(node.definition_required),
      node.evidence_text || "",
      Array.isArray(node.evidence_span) ? node.evidence_span.join(":") : "",
    ]);
  }
}

const templateRows = templates.map((row) => [
  row.template_id,
  row.support_count,
  row.logic_signature,
  row.representative_query_id,
  row.representative_query,
  row.readable_templates?.standard || "",
  row.readable_templates?.concise || "",
  row.readable_templates?.colloquial || "",
  compact(row.slot_definitions),
  join(row.source_query_ids),
  row.review_status || "pending",
  compact(row.executable_template),
]);

const generatedRows = generated.map((row) => [
  row.generated_id,
  row.template_id,
  row.representative_query_id,
  row.style,
  row.generated_query,
  Boolean(row.equivalent),
  join(row.semantic_differences),
  join(row.validation_errors),
  row.review_status || "pending",
]);

const definitionRows = [
  ["schema_version", "执行语义 Schema 版本", "semantic_records.jsonl", "1.0"],
  ["operation", "filter/rank/aggregate/compare/backtest/strategy/other", "Codex + 校验", "filter"],
  ["where", "由 all/any/not/predicate 构成的布尔条件树", "执行语义", "ALL(range, signal, NOT(scope))"],
  ["evidence_span", "原问题中的零起始、左闭右开字符区间", "原始问题", "[0, 10]"],
  ["opaque_predicate", "保留但不擅自定义的口径依赖或未结构化条件", "执行语义", "多头排列"],
  ["executable_template", "对代表 AST 做槽位化得到的可执行模板", "模板归并", "含{日期1}等占位符"],
  ["readable_templates", "standard/concise/colloquial 三种同语义表达", "AST 渲染", "规范、简洁、口语"],
  ["passed", "结构和证据校验通过；仍需完成两轮独立语义审核", "状态", "不可等同人工批准"],
  ["pending_review", "存在口径依赖、未映射文本或审核尚未完成", "状态", "进入问题语义审核"],
  ["rejected", "存在确定性冲突或无效结构", "状态", "不得进入批准模板"],
  ["template review_status", "pending/approved/rejected，必须人工填写", "模板审核", "未审核模板不得发布"],
  ["equivalent", "生成问句反向 AST 与代表 AST 是否完全一致", "最终复核", "TRUE/FALSE"],
];

const workbook = Workbook.create();
const summary = workbook.worksheets.add("统计概览");
const semanticSheet = workbook.worksheets.add("问题语义审核");
const templateSheet = workbook.worksheets.add("模板审核");
const generatedSheet = workbook.worksheets.add("生成问句审核");
const detailSheet = workbook.worksheets.add("条件明细");
const definitionsSheet = workbook.worksheets.add("字段说明");

const colors = {
  navy: "#17324D",
  teal: "#157A6E",
  blue: "#EAF2F8",
  green: "#EAF6F2",
  amber: "#FFF4D6",
  red: "#FCE8E6",
  border: "#D7E0E8",
};

function title(sheet, endColumn, text) {
  sheet.mergeCells(`A1:${endColumn}1`);
  sheet.getRange("A1").values = [[text]];
  sheet.getRange(`A1:${endColumn}1`).format = {
    fill: colors.navy,
    font: { bold: true, color: "#FFFFFF", size: 15 },
    verticalAlignment: "center",
  };
  sheet.getRange(`A1:${endColumn}1`).format.rowHeight = 30;
  sheet.showGridLines = false;
}

function buildTable(sheet, headers, rows, endColumn, tableName, widths, wrapColumns = []) {
  sheet.getRange(`A3:${endColumn}3`).values = [headers];
  const endRow = Math.max(4, rows.length + 3);
  if (rows.length) sheet.getRange(`A4:${endColumn}${rows.length + 3}`).values = rows;
  sheet.getRange(`A3:${endColumn}3`).format = { fill: colors.teal, font: { bold: true, color: "#FFFFFF" }, wrapText: true };
  sheet.getRange(`A3:${endColumn}${endRow}`).format.borders = {
    insideHorizontal: { style: "thin", color: colors.border },
    bottom: { style: "thin", color: colors.border },
  };
  for (const column of wrapColumns) sheet.getRange(`${column}4:${column}${endRow}`).format.wrapText = true;
  widths.forEach((width, index) => sheet.getRangeByIndexes(0, index, endRow, 1).format.columnWidth = width);
  sheet.freezePanes.freezeRows(3);
  sheet.freezePanes.freezeColumns(1);
  sheet.tables.add(`A3:${endColumn}${endRow}`, true, tableName).style = "TableStyleMedium2";
  return endRow;
}

title(summary, "F", "双层金融用户问题模板数据 - 统计概览");
summary.getRange("A3:B13").values = [
  ["指标", "值"],
  ["源问题数", manifest.source_records],
  ["语义通过", manifest.semantic_passed],
  ["语义待审核", manifest.semantic_pending_review],
  ["语义拒绝", manifest.semantic_rejected],
  ["语义审核记录", manifest.semantic_review_records],
  ["模板数", manifest.templates],
  ["已批准模板", manifest.templates_approved],
  ["生成问句", manifest.generated_queries],
  ["反向等价", manifest.generated_equivalent],
  ["生成待审核", manifest.generated_needs_review],
];
summary.getRange("A3:B3").format = { fill: colors.teal, font: { bold: true, color: "#FFFFFF" } };
summary.getRange("A3:B13").format.borders = { preset: "all", style: "thin", color: colors.border };
summary.getRange("B4:B13").format.numberFormat = "#,##0";
summary.getRange("D3:F8").values = [
  ["运行信息", "", ""],
  ["Schema", manifest.schema_version, ""],
  ["Prompt", manifest.prompt_version, ""],
  ["输入文件", manifest.input_file, ""],
  ["输入 SHA256", manifest.input_sha256, ""],
  ["说明", "所有模板默认 pending，人工批准后才能进入 approved 集。", ""],
];
summary.getRange("D3:F3").merge();
summary.getRange("D3:F3").format = { fill: colors.navy, font: { bold: true, color: "#FFFFFF" } };
summary.getRange("E4:F8").merge(true);
summary.getRange("D3:F8").format.borders = { preset: "outside", style: "thin", color: colors.border };
summary.getRange("E4:F8").format.wrapText = true;
[22, 16, 4, 18, 46, 24].forEach((width, index) => summary.getRangeByIndexes(0, index, 15, 1).format.columnWidth = width);
summary.getRange("D7:F7").format.rowHeight = 34;
summary.getRange("D8:F8").format.rowHeight = 34;
summary.freezePanes.freezeRows(2);

title(semanticSheet, "M", "问题语义审核");
const semanticEnd = buildTable(
  semanticSheet,
  ["query_id", "原始问题", "任务", "目标", "市场范围", "谓词数", "歧义", "未映射文本", "一审", "二审", "状态", "校验错误", "AST摘要"],
  semanticRows,
  "M",
  "SemanticReviewTable",
  [14, 48, 12, 12, 18, 10, 24, 30, 13, 13, 16, 26, 70],
  ["B", "G", "H", "L"],
);
semanticSheet.getRange(`A4:M${semanticEnd}`).format.rowHeight = 42;
semanticSheet.getRange(`K4:K${semanticEnd}`).conditionalFormats.add("containsText", { text: "passed", format: { fill: colors.green, font: { color: "#12634F", bold: true } } });
semanticSheet.getRange(`K4:K${semanticEnd}`).conditionalFormats.add("containsText", { text: "pending", format: { fill: colors.amber, font: { color: "#8A5A00", bold: true } } });
semanticSheet.getRange(`K4:K${semanticEnd}`).conditionalFormats.add("containsText", { text: "rejected", format: { fill: colors.red, font: { color: "#A12622", bold: true } } });

title(templateSheet, "L", "模板审核");
const templateEnd = buildTable(
  templateSheet,
  ["template_id", "支持数", "逻辑签名", "代表query_id", "代表原句", "规范模板", "简洁模板", "口语模板", "槽位定义", "来源query_id", "审核状态", "执行模板"],
  templateRows,
  "L",
  "TemplateReviewTable",
  [18, 10, 30, 16, 45, 52, 52, 52, 56, 34, 15, 72],
  ["C", "E", "F", "G", "H"],
);
templateSheet.getRange(`A4:L${templateEnd}`).format.rowHeight = 54;
templateSheet.getRange(`K4:K${templateEnd}`).dataValidation = { rule: { type: "list", values: ["pending", "approved", "rejected"] } };
templateSheet.getRange(`K4:K${templateEnd}`).conditionalFormats.add("containsText", { text: "approved", format: { fill: colors.green, font: { color: "#12634F", bold: true } } });
templateSheet.getRange(`K4:K${templateEnd}`).conditionalFormats.add("containsText", { text: "pending", format: { fill: colors.amber, font: { color: "#8A5A00", bold: true } } });
templateSheet.getRange(`K4:K${templateEnd}`).conditionalFormats.add("containsText", { text: "rejected", format: { fill: colors.red, font: { color: "#A12622", bold: true } } });

title(generatedSheet, "I", "生成问句审核");
const generatedEnd = buildTable(
  generatedSheet,
  ["generated_id", "template_id", "代表query_id", "风格", "生成问句", "AST等价", "差异字段", "校验错误", "审核状态"],
  generatedRows,
  "I",
  "GeneratedQueryReviewTable",
  [30, 18, 16, 12, 58, 12, 26, 26, 15],
  ["E", "G", "H"],
);
generatedSheet.getRange(`A4:I${generatedEnd}`).format.rowHeight = 36;
generatedSheet.getRange(`I4:I${generatedEnd}`).dataValidation = { rule: { type: "list", values: ["pending", "approved", "needs_review", "rejected"] } };
generatedSheet.getRange(`F4:F${generatedEnd}`).conditionalFormats.add("cellIs", { operator: "equal", formula: "TRUE", format: { fill: colors.green, font: { color: "#12634F", bold: true } } });
generatedSheet.getRange(`F4:F${generatedEnd}`).conditionalFormats.add("cellIs", { operator: "equal", formula: "FALSE", format: { fill: colors.red, font: { color: "#A12622", bold: true } } });

title(detailSheet, "N", "条件明细（每行一个 AST 谓词）");
const detailEnd = buildTable(
  detailSheet,
  ["query_id", "节点路径", "逻辑上下文", "谓词类型", "时间", "指标", "运算符", "下限/值", "上限", "单位", "信号/排除值", "需定义", "证据文本", "证据区间"],
  conditionRows,
  "N",
  "ConditionDetailTable",
  [14, 34, 22, 22, 17, 18, 20, 14, 14, 14, 24, 12, 38, 16],
  ["B", "C", "K", "M"],
);
detailSheet.getRange(`A4:N${detailEnd}`).format.rowHeight = 32;

title(definitionsSheet, "D", "字段与审核规则说明");
const definitionsEnd = buildTable(
  definitionsSheet,
  ["字段/状态", "含义", "来源", "示例"],
  definitionRows,
  "D",
  "FieldDefinitionsTable",
  [28, 68, 24, 46],
  ["B", "D"],
);
definitionsSheet.getRange(`A4:D${definitionsEnd}`).format.rowHeight = 30;

if (previewDirArg) {
  const previewDir = path.resolve(previewDirArg);
  await fs.mkdir(previewDir, { recursive: true });
  const previews = [
    ["统计概览", "A1:F13"],
    ["问题语义审核", `A1:M${Math.min(semanticEnd, 12)}`],
    ["模板审核", `A1:L${Math.min(templateEnd, 10)}`],
    ["生成问句审核", `A1:I${Math.min(generatedEnd, 12)}`],
    ["条件明细", `A1:N${Math.min(conditionRows.length + 3, 12)}`],
    ["字段说明", `A1:D${definitionRows.length + 3}`],
  ];
  for (const [sheetName, range] of previews) {
    const preview = await workbook.render({ sheetName, range, scale: 1.1, format: "png" });
    await fs.writeFile(path.join(previewDir, `${sheetName}.png`), new Uint8Array(await preview.arrayBuffer()));
  }
}

const checks = [];
for (const [sheetName, range] of [
  ["统计概览", "A1:F13"],
  ["问题语义审核", `A1:M${Math.min(semanticEnd, 8)}`],
  ["模板审核", `A1:L${Math.min(templateEnd, 8)}`],
  ["生成问句审核", `A1:I${Math.min(generatedEnd, 8)}`],
  ["条件明细", `A1:N${Math.min(conditionRows.length + 3, 8)}`],
  ["字段说明", `A1:D${definitionRows.length + 3}`],
]) {
  const check = await workbook.inspect({ kind: "table", range: `${sheetName}!${range.split("!").pop()}`, include: "values,formulas", tableMaxRows: 8, tableMaxCols: 14 });
  checks.push({ sheetName, check: check.ndjson });
}
const errors = await workbook.inspect({ kind: "match", searchTerm: "#REF!|#DIV/0!|#VALUE!|#NAME\\?|#N/A", options: { useRegex: true, maxResults: 100 }, summary: "final formula error scan" });
const exported = await SpreadsheetFile.exportXlsx(workbook);
await exported.save(outputPath);
await fs.rm(outputPath + ".inspect.ndjson", { force: true });
console.log(JSON.stringify({ output: outputPath, semantics: semantics.length, templates: templates.length, generated: generated.length, conditions: conditionRows.length, checks: checks.length }));
console.log(errors.ndjson);
