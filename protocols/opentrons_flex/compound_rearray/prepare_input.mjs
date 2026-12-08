import crypto from "node:crypto";
import fs from "node:fs/promises";
import path from "node:path";
import { FileBlob, SpreadsheetFile, Workbook } from "@oai/artifact-tool";

function parseArgs(argv) {
  const args = {};
  for (let i = 0; i < argv.length; i += 1) {
    const token = argv[i];
    if (!token.startsWith("--")) continue;
    const key = token.slice(2);
    const value = argv[i + 1];
    if (value == null || value.startsWith("--")) {
      args[key] = true;
    } else {
      args[key] = value;
      i += 1;
    }
  }
  return args;
}

function normalizeCell(value) {
  if (value === undefined || value === "") return null;
  return value;
}

const args = parseArgs(process.argv.slice(2));
if (!args.input || !args.output) {
  throw new Error("Usage: node prepare_input.mjs --input <xlsx> --output <json> [--override <csv>]");
}

const inputPath = path.resolve(args.input);
const outputPath = path.resolve(args.output);
const inputBytes = await fs.readFile(inputPath);
const inputSha256 = crypto.createHash("sha256").update(inputBytes).digest("hex");
const workbook = await SpreadsheetFile.importXlsx(await FileBlob.load(inputPath));
const sheet = workbook.worksheets.getItem("Sheet1");
const used = sheet.getUsedRange(true);
const values = used.values;
if (!values || values.length < 2) throw new Error("Sheet1 has no compound records");

const headers = values[0].map((v) => String(v ?? "").trim());
const required = ["CdId", "Smiles", "ID", "Weight, mg", "MW", "SALTDATA", "Plate", "Row", "Col", "备注"];
for (const name of required) {
  if (!headers.includes(name)) throw new Error(`Missing required column: ${name}`);
}
const index = Object.fromEntries(headers.map((name, i) => [name, i]));
const records = values.slice(1).map((row, rowOffset) => ({
  source_row_number: rowOffset + 2,
  CdId: normalizeCell(row[index.CdId]),
  Smiles: normalizeCell(row[index.Smiles]),
  ID: normalizeCell(row[index.ID]),
  "Weight, mg": normalizeCell(row[index["Weight, mg"]]),
  MW: normalizeCell(row[index.MW]),
  SALTDATA: normalizeCell(row[index.SALTDATA]),
  Plate: normalizeCell(row[index.Plate]),
  Row: normalizeCell(row[index.Row]),
  Col: normalizeCell(row[index.Col]),
  备注: normalizeCell(row[index["备注"]]),
}));

let overrides = [];
if (args.override) {
  const overrideText = await fs.readFile(path.resolve(args.override), "utf8");
  const overrideWorkbook = await Workbook.fromCSV(overrideText.replace(/^\uFEFF/, ""), { sheetName: "Overrides" });
  const overrideValues = overrideWorkbook.worksheets.getItem("Overrides").getUsedRange(true).values;
  if (overrideValues?.length > 1) {
    const overrideHeaders = overrideValues[0].map((v) => String(v ?? "").trim());
    const oi = Object.fromEntries(overrideHeaders.map((name, i) => [name, i]));
    if (!("ID" in oi) || !("target_mz" in oi)) {
      throw new Error("Override CSV must contain ID,target_mz columns");
    }
    overrides = overrideValues.slice(1).filter((r) => r[oi.ID] != null && r[oi.ID] !== "").map((r) => ({
      ID: String(r[oi.ID]).trim(),
      target_mz: r[oi.target_mz],
      ion_label: "ion_label" in oi ? normalizeCell(r[oi.ion_label]) : null,
      note: "note" in oi ? normalizeCell(r[oi.note]) : null,
    }));
  }
}

await fs.mkdir(path.dirname(outputPath), { recursive: true });
await fs.writeFile(outputPath, JSON.stringify({
  source: {
    path: inputPath,
    sha256: inputSha256,
    sheet: "Sheet1",
    range: used.address,
  },
  headers,
  records,
  overrides,
}, null, 2), "utf8");

console.log(JSON.stringify({ records: records.length, overrides: overrides.length, output: outputPath }));

