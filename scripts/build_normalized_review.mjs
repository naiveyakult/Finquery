import fs from "node:fs/promises";
import path from "node:path";
import { SpreadsheetFile, Workbook } from "@oai/artifact-tool";


const [inputPath, outputPath, previewDir] = process.argv.slice(2);
if (!inputPath || !outputPath) {
  throw new Error("用法: node build_normalized_review.mjs normalized_queries.jsonl normalized_query_review.xlsx [preview_dir]");
}

const text = await fs.readFile(inputPath, "utf8");
const rows = text.split(/\r?\n/).filter(Boolean).map((line, index) => {
  try {
    return JSON.parse(line);
  } catch (error) {
    throw new Error(`normalized_queries.jsonl 第 ${index + 1} 行无效: ${error.message}`);
  }
});

const join = (values) => Array.isArray(values) ? values.join("、") : "";
const exclusionText = (row) => join((row.exclusions || []).map((item) => item.value));
const reviewRows = rows.map((row) => [
  row.query_id,
  row.raw_query,
  row.normalized_query,
  row.task_action,
  row.target_entity,
  join(row.market_scopes),
  (row.conditions || []).length,
  exclusionText(row),
  join(row.requested_output_fields),
  join(row.default_output_fields),
  join(row.result_metrics),
  row.output_field_source,
  join(row.unique_dates),
  row.normalization_status,
  join(row.review_reasons),
  row.unparsed_text || "",
]);

const conditionRows = [];
for (const row of rows) {
  for (const condition of row.conditions || []) {
    conditionRows.push([
      row.query_id,
      condition.condition_id,
      condition.condition_type,
      condition.date || "",
      condition.metric || "",
      condition.signal || "",
      condition.operator || "",
      condition.lower ?? "",
      condition.upper ?? "",
      condition.unit || "",
      false,
      Boolean(condition.requires_definition),
      condition.raw_text || "",
      condition.normalized_text || "",
    ]);
  }
  for (const [index, exclusion] of (row.exclusions || []).entries()) {
    conditionRows.push([
      row.query_id,
      `E${String(index + 1).padStart(3, "0")}`,
      "exclusion_rule",
      "",
      "",
      exclusion.value,
      "exclude",
      "",
      "",
      exclusion.category || "",
      true,
      false,
      exclusion.raw_text || "",
      `排除${exclusion.value}`,
    ]);
  }
}

const fieldRows = [
  ["query_id", "样本唯一标识", "输入或系统生成", "Q000001"],
  ["raw_query", "未经语义改写的原始问题", "原始数据", "4月17日量比3-5……"],
  ["normalized_query", "由完整结构化条件重建的规范问句；有未解析内容时保留原表达", "标准化层", "筛选4月17日量比在3至5之间……"],
  ["conditions", "筛选条件明细，包含时间、指标或信号、关系、边界和单位", "标准化层", "换手率在5%至10%之间"],
  ["exclusions", "明确排除的市场、板块或股票状态", "标准化层", "北交所、科创板、ST"],
  ["market_scopes", "明确包含的市场范围；与排除项分开保存", "标准化层", "沪深A股"],
  ["requested_output_fields", "用户明确要求展示的字段", "用户原文", "股票代码、换手率"],
  ["default_output_fields", "未指定返回字段时补充的最小身份字段", "system_default", "股票代码、股票简称"],
  ["result_metrics", "用户明确要求展示的业务指标；条件指标不会自动进入", "用户原文", "换手率"],
  ["normalization_status", "通过 / 待审核 / 拒绝", "标准化规则", "待审核"],
  ["review_reasons", "口径依赖、未结构化条件或单位冲突等原因", "标准化规则", "口径依赖:多头排列"],
  ["通过", "条件已完整结构化且没有已知口径冲突", "状态定义", "可进入低风险增强评估"],
  ["待审核", "保留原意，但存在口径依赖或解析残留", "状态定义", "不能进入高置信增强集"],
  ["拒绝", "存在确定性语义冲突，例如区间单位不一致", "状态定义", "不生成增强候选"],
];

const workbook = Workbook.create();
const review = workbook.worksheets.add("问题审核");
const detail = workbook.worksheets.add("条件明细");
const definitions = workbook.worksheets.add("字段说明");

const navy = "#17324D";
const teal = "#157A6E";
const paleBlue = "#EAF2F8";
const paleGreen = "#EAF6F2";
const paleAmber = "#FFF4D6";
const paleRed = "#FCE8E6";
const lightBorder = "#D7E0E8";

review.mergeCells("A1:P1");
review.getRange("A1").values = [["问财复杂取数问题标准化审核表"]];
review.getRange("A1:P1").format = {
  fill: navy,
  font: { bold: true, color: "#FFFFFF", size: 16 },
  verticalAlignment: "center",
};
review.getRange("A1:P1").format.rowHeight = 30;

review.getRange("A2:H2").values = [["样本总数", rows.length, "通过", "", "待审核", "", "拒绝", ""]];
const dataEnd = Math.max(5, reviewRows.length + 4);
review.getRange("D2").formulas = [[`=COUNTIF(N5:N${dataEnd},"通过")`]];
review.getRange("F2").formulas = [[`=COUNTIF(N5:N${dataEnd},"待审核")`]];
review.getRange("H2").formulas = [[`=COUNTIF(N5:N${dataEnd},"拒绝")`]];
review.getRange("A2:H2").format = {
  fill: paleBlue,
  font: { bold: true, color: navy },
  borders: { preset: "outside", style: "thin", color: lightBorder },
};

const reviewHeaders = [
  "query_id", "原始问题", "标准化问题", "任务动作", "目标实体", "市场范围", "条件数", "排除条件",
  "用户指定字段", "系统默认字段", "结果指标", "字段来源", "唯一日期", "状态", "审核原因", "未解析文本",
];
review.getRange("A4:P4").values = [reviewHeaders];
if (reviewRows.length) {
  review.getRange(`A5:P${dataEnd}`).values = reviewRows;
}
review.getRange(`A4:P${dataEnd}`).format.borders = {
  insideHorizontal: { style: "thin", color: lightBorder },
  bottom: { style: "thin", color: lightBorder },
};
review.getRange("A4:P4").format = { fill: teal, font: { bold: true, color: "#FFFFFF" }, wrapText: true };
review.getRange(`B5:C${dataEnd}`).format.wrapText = true;
review.getRange(`F5:K${dataEnd}`).format.wrapText = true;
review.getRange(`O5:P${dataEnd}`).format.wrapText = true;
review.getRange(`G5:G${dataEnd}`).format.numberFormat = "0";
review.freezePanes.freezeRows(4);
review.freezePanes.freezeColumns(1);
review.showGridLines = false;
review.tables.add(`A4:P${dataEnd}`, true, "NormalizedQueryReviewTable").style = "TableStyleMedium2";
review.getRange(`N5:N${dataEnd}`).conditionalFormats.add("containsText", { text: "通过", format: { fill: paleGreen, font: { color: "#12634F", bold: true } } });
review.getRange(`N5:N${dataEnd}`).conditionalFormats.add("containsText", { text: "待审核", format: { fill: paleAmber, font: { color: "#8A5A00", bold: true } } });
review.getRange(`N5:N${dataEnd}`).conditionalFormats.add("containsText", { text: "拒绝", format: { fill: paleRed, font: { color: "#A12622", bold: true } } });

const reviewWidths = [14, 46, 52, 12, 10, 18, 9, 24, 24, 24, 20, 17, 18, 11, 34, 28];
reviewWidths.forEach((width, index) => review.getRangeByIndexes(0, index, dataEnd, 1).format.columnWidth = width);
review.getRange(`A5:P${dataEnd}`).format.rowHeight = 42;
review.getRange(`A5:P${Math.min(dataEnd, 204)}`).format.rowHeight = 54;

detail.mergeCells("A1:N1");
detail.getRange("A1").values = [["条件明细（每行一个条件或排除项）"]];
detail.getRange("A1:N1").format = { fill: navy, font: { bold: true, color: "#FFFFFF", size: 15 } };
const detailHeaders = ["query_id", "condition_id", "类型", "日期/时间", "指标", "信号/排除项", "关系", "下限", "上限", "单位", "是否排除", "是否需定义口径", "原始片段", "标准化片段"];
detail.getRange("A3:N3").values = [detailHeaders];
const detailEnd = Math.max(4, conditionRows.length + 3);
if (conditionRows.length) {
  detail.getRange(`A4:N${detailEnd}`).values = conditionRows;
}
detail.getRange("A3:N3").format = { fill: teal, font: { bold: true, color: "#FFFFFF" }, wrapText: true };
detail.getRange(`A3:N${detailEnd}`).format.borders = {
  insideHorizontal: { style: "thin", color: lightBorder },
  bottom: { style: "thin", color: lightBorder },
};
detail.getRange(`M4:N${detailEnd}`).format.wrapText = true;
detail.freezePanes.freezeRows(3);
detail.freezePanes.freezeColumns(2);
detail.showGridLines = false;
detail.tables.add(`A3:N${detailEnd}`, true, "NormalizedConditionDetailTable").style = "TableStyleMedium4";
const detailWidths = [14, 13, 20, 16, 17, 20, 20, 12, 12, 14, 12, 17, 28, 34];
detailWidths.forEach((width, index) => detail.getRangeByIndexes(0, index, detailEnd, 1).format.columnWidth = width);

definitions.mergeCells("A1:D1");
definitions.getRange("A1").values = [["字段与审核规则说明"]];
definitions.getRange("A1:D1").format = { fill: navy, font: { bold: true, color: "#FFFFFF", size: 15 } };
definitions.getRange("A3:D3").values = [["字段/状态", "含义", "来源", "示例"]];
definitions.getRange(`A4:D${fieldRows.length + 3}`).values = fieldRows;
definitions.getRange("A3:D3").format = { fill: teal, font: { bold: true, color: "#FFFFFF" } };
definitions.getRange(`A3:D${fieldRows.length + 3}`).format.borders = {
  insideHorizontal: { style: "thin", color: lightBorder },
  bottom: { style: "thin", color: lightBorder },
};
definitions.getRange(`A4:D${fieldRows.length + 3}`).format.wrapText = true;
definitions.freezePanes.freezeRows(3);
definitions.showGridLines = false;
definitions.tables.add(`A3:D${fieldRows.length + 3}`, true, "NormalizationFieldDefinitionsTable").style = "TableStyleMedium2";
[24, 58, 22, 42].forEach((width, index) => definitions.getRangeByIndexes(0, index, fieldRows.length + 3, 1).format.columnWidth = width);
definitions.getRange(`A4:D${fieldRows.length + 3}`).format.rowHeight = 32;

await fs.mkdir(path.dirname(outputPath), { recursive: true });
if (previewDir) {
  await fs.mkdir(previewDir, { recursive: true });
  for (const [sheetName, range] of [["问题审核", "A1:P16"], ["条件明细", "A1:N18"], ["字段说明", `A1:D${fieldRows.length + 3}`]]) {
    const preview = await workbook.render({ sheetName, range, scale: 1.25, format: "png" });
    await fs.writeFile(path.join(previewDir, `${sheetName}.png`), new Uint8Array(await preview.arrayBuffer()));
  }
}

const exported = await SpreadsheetFile.exportXlsx(workbook);
await exported.save(outputPath);

const reviewCheck = await workbook.inspect({ kind: "table", range: `问题审核!A1:P${Math.min(dataEnd, 12)}`, include: "values,formulas", tableMaxRows: 12, tableMaxCols: 16 });
const detailCheck = await workbook.inspect({ kind: "table", range: `条件明细!A1:N${Math.min(detailEnd, 12)}`, include: "values,formulas", tableMaxRows: 12, tableMaxCols: 14 });
const errors = await workbook.inspect({ kind: "match", searchTerm: "#REF!|#DIV/0!|#VALUE!|#NAME\\?|#N/A", options: { useRegex: true, maxResults: 100 }, summary: "final formula error scan" });
console.log(JSON.stringify({ rows: rows.length, condition_rows: conditionRows.length, output: outputPath }));
console.log(reviewCheck.ndjson);
console.log(detailCheck.ndjson);
console.log(errors.ndjson);
