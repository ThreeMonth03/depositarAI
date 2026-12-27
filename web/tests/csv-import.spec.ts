import { spawnSync } from "node:child_process";
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { expect, test } from "@playwright/test";

import { importExamples, importGuide } from "../src/csv-preview-text";
import type {
  CsvLayout,
  CsvResourceContext,
} from "../src/generated/public-types";
import en from "../src/locale-en";
import zhTW from "../src/locale-zh-tw";

const csv: CsvResourceContext = {
  resource_id: "11111111-1111-4111-8111-111111111111",
  name: "河川水質.csv",
  format: "CSV",
  url: "https://data.depositar.io/dataset/water/resource/11111111-1111-4111-8111-111111111111",
  columns: ["採樣日期", "測站", "水溫"],
  excerpt: "",
};

const checked: CsvLayout = {
  encoding: "utf-8",
  separator: ",",
  header_line: 1,
  column_count: 3,
  positions: [1, 2, 3],
  certain: true,
};

const english = en("", "");
const chinese = zhTW("", "");

function preview(fields: Partial<CsvResourceContext>, m = english) {
  return importGuide({ ...csv, ...fields }, m);
}

test("the import guide uses the first match and its original position", () => {
  const layout: CsvLayout = {
    ...checked,
    separator: ";",
    header_line: 4,
    column_count: 40,
    positions: [1, 39, 40],
  };
  const guide = preview({ csv_layout: layout, matching_columns: [1, 2] })!;
  expect(guide.text).toContain("semicolon");
  expect(guide.text).toContain("line 4");
  expect(guide.text).toContain("column 39");
  expect(guide.text).toContain("測站");
  expect(guide.text).not.toContain("採樣日期");
  expect(guide.text).not.toContain("row 4");
  expect(guide.text).toContain("start with zero");
  expect(guide.text).toContain("text");
  expect(guide.examples?.python).toContain("csv.reader");
  expect(guide.examples?.r).toContain("colClasses");
  const first = preview({ csv_layout: layout }, chinese)!;
  expect(first.examples).toEqual(importExamples(layout, chinese));
  expect(first.text).toContain("第 1 欄");
  expect(first.text).toContain("「採樣日期」");
  expect(first.text).toContain("第 4 行");
  expect(first.text).not.toContain("第 4 列");
  const unnumbered = preview({
    csv_layout: { ...layout, positions: [] },
    matching_columns: [1],
  })!;
  expect(unnumbered.text).toContain("測站");
  expect(unnumbered.text).not.toMatch(/column \d|undefined/);
  expect(unnumbered.examples).toEqual(
    importExamples({ ...layout, positions: [] }, english),
  );
});

test("tentative layouts give hints alone and old cards omit the guide", () => {
  expect(preview({})).toBeUndefined();
  const uncertain = { ...checked, certain: false };
  const big5 = preview({ csv_layout: { ...uncertain, encoding: "cp950" } })!;
  expect(big5.text).toContain("Big5");
  expect(big5.text).toContain("Try");
  expect(big5.text).toContain("採樣日期");
  expect(big5.examples).toBeUndefined();
  const single = preview(
    {
      columns: ["代碼"],
      csv_layout: {
        ...uncertain,
        separator: null,
        column_count: 1,
        positions: [1],
      },
    },
    chinese,
  )!;
  expect(single.text).toContain("「代碼」");
  expect(single.text).toContain("可能");
  expect(single.text).not.toMatch(/逗號|null|undefined/);
  expect(single.examples).toBeUndefined();
});

function runPython(code: string, file: string | Buffer) {
  const cwd = mkdtempSync(join(tmpdir(), "csv-"));
  try {
    writeFileSync(join(cwd, "data.csv"), file);
    return spawnSync("python3", ["-B", "-c", code], {
      cwd,
      encoding: "utf8",
    });
  } finally {
    rmSync(cwd, { recursive: true, force: true });
  }
}

test("the first match after a gap prints five values from column 39", () => {
  const layout = { ...checked, column_count: 40, positions: [1, 39, 40] };
  const code = preview({
    csv_layout: layout,
    matching_columns: [1, 2],
  })!.examples!;
  const middle = ",".repeat(38);
  const file = [
    "日期" + middle + "測站,水溫",
    ...["09007", "NA", '"a\nb"', "004", "005", "006"].map(
      (value) => "1" + middle + value + ",18",
    ),
  ].join("\n");
  const result = runPython(code.python, file);
  expect(result.status, result.stderr).toBe(0);
  expect(result.stdout.split("\n").slice(1)).toEqual([
    "測站 ['09007', 'NA', 'a\\nb', '004', '005']",
    "",
  ]);
  expect(code.r).toContain("column <- 39");
  expect(code.r).toContain("names(rows)[column]");
  expect(code.r).toContain("print(rows[[column]])");
});

test("swapped headings prompt a check and keep the original position", () => {
  for (const m of [english, chinese]) {
    const code = preview(
      { csv_layout: checked, matching_columns: [1] },
      m,
    )!.examples!;
    const file = "測站,日期,水溫\n09007,1,18\n001,2,19";
    const result = runPython(code.python, file);
    expect(result.status, result.stderr).toBe(0);
    const warning =
      m === english ? "The column name differs" : "欄名和卡片不同";
    const [, check, values] = result.stdout.split("\n");
    expect(check).toContain(warning);
    expect(check).toContain("測站");
    expect(check).toContain("日期");
    expect(values).toBe("日期 ['1', '2']");
    expect(code.r).toContain("if (clean(heading) != clean(expected))");
    expect(code.r).toContain(warning);
    expect(code.r).toContain("測站");
  }
});

test("a quoted duplicate with a backslash selects its own values", () => {
  const name = '站名 "A"\\B';
  const code = preview({
    columns: [name, name, "水溫"],
    csv_layout: checked,
    matching_columns: [1],
  })!.examples!;
  const header = '"站名 ""A""\\B"';
  const file = [header + "," + header + ",水溫", "a,b,1", "c,d,2"].join("\n");
  const result = runPython(code.python, file);
  expect(result.status, result.stderr).toBe(0);
  expect(result.stdout.split("\n").slice(1)).toEqual([
    name + " ['b', 'd']",
    "",
  ]);
  expect(code.r).toContain(JSON.stringify(name));
});

test("local examples skip physical lines and preserve codes as text", () => {
  const examples = importExamples(
    { ...checked, encoding: "utf-8-sig", separator: "\t", header_line: 4 },
    english,
  );
  expect(examples?.r).toContain("skip=3");
  expect(examples?.r).toContain('colClasses="character", na.strings=NULL');
  expect(
    importExamples({ ...checked, certain: false }, english),
  ).toBeUndefined();
});

test("a quoted title spans two lines and equal widths allow changed data", () => {
  const code = importExamples(
    { ...checked, encoding: "utf-8-sig", separator: ";", header_line: 3 },
    english,
  )!;
  expect(code.r).toContain("skip=2");
  for (const [heading, value] of [
    ["測站;日期;水溫", "18"],
    ["日期;測站;水溫", "18"],
    ["測站;日期;水溫", "19"],
  ]) {
    const file = [
      '\uFEFF"水質\r\n調查"',
      heading,
      "09007;113/01/01;" + value,
      "001;113/01/02;19",
    ].join("\r\n");
    const result = runPython(code.python, file);
    expect(result.status, result.stderr).toBe(0);
    expect(result.stdout).toContain(heading.split(";").join("', '"));
    expect(result.stdout).toContain("['09007', '113/01/01', '" + value + "']");
    expect(result.stdout).toContain(
      "First 2 rows, with the expected number of columns:",
    );
  }
  expect(code.r).toContain("expected number of columns");
});

test("Python reads the first five CSV records as text", () => {
  const rows = [
    ["09007", "民國113年1月2日", "NA"],
    ["001", "113/01/03", "12.5"],
    ["002", "113/01/04", "a,b"],
    ["003", "113/01/05", "a;b"],
    ["004", "113/01/06", "a\nb"],
    ["005", "113/01/07", "last"],
  ];
  const data = rows.map((row) => row.map((cell) => '"' + cell + '"'));
  const expected = [
    "['縣市代碼', '日期', '水溫']",
    "[['09007', '民國113年1月2日', 'NA'], ['001', '113/01/03', '12.5'],",
    "['002', '113/01/04', 'a,b'], ['003', '113/01/05', 'a;b'],",
    "['004', '113/01/06', 'a\\nb']]",
  ].join(" ");
  for (const separator of [",", ";", "\t"] as const) {
    const file = [["縣市代碼", "日期", "水溫"], ...data].map((row) =>
      row.join(separator),
    );
    const code = importExamples({ ...checked, separator }, english);
    const result = runPython(code!.python, file.join("\r\n"));
    expect(result.status, result.stderr).toBe(0);
    expect(result.stdout.trim()).toBe(
      "First 5 rows, with the expected number of columns: " + expected,
    );
  }
});

test("Python counts two rows after notes and a quoted header", () => {
  for (const [notes, line] of [
    ["調查", 2],
    ["調查\n標題", 3],
    ['"調查\n標題"', 3],
  ] as const) {
    const settings: CsvLayout = {
      ...checked,
      encoding: "utf-8-sig",
      separator: ";",
      header_line: line,
    };
    const code = importExamples(settings, chinese)!.python;
    const file = [
      "\uFEFF" + notes,
      '縣市代碼;日期;"水\n溫"',
      "09007;113/01/01;18",
      "09007;113/01/02;19",
    ].join("\n");
    const result = runPython(code, file);
    expect(result.status, result.stderr).toBe(0);
    expect(result.stdout.trim()).toBe(
      "前 2 列，欄數正確： ['縣市代碼', '日期', '水\\n溫'] " +
        "[['09007', '113/01/01', '18'], ['09007', '113/01/02', '19']]",
    );
  }
});

test("both imports ignore whitespace in the matched heading", () => {
  for (const m of [english, chinese]) {
    const fields = { csv_layout: checked, matching_columns: [2] };
    const code = preview(fields, m)!.examples!;
    for (const heading of [" 水溫   ", '"水\r\n溫"']) {
      const file = "縣市代碼,日期," + heading + "\n001,1,18\n002,2,19";
      const result = runPython(code.python, file);
      expect(result.status, result.stderr).toBe(0);
      expect(result.stdout).not.toContain(m.csvHeadingCheck);
      expect(result.stdout).toContain("['18', '19']");
    }
    expect(code.r).toContain('gsub("[[:space:]]", "", x)');
  }
});

test("Both recipes explain invalid widths and short files", () => {
  for (const m of [english, chinese]) {
    const code = importExamples(checked, m)!;
    expect(code.r).not.toContain("names(rows)");
    for (const [file, error] of [
      ["a,b", m.csvWidthError],
      ["a,b,c\n1,2,3\n4,5", m.csvWidthError],
      ["a,b,c\n1,2,3", m.csvShortError],
      ['a,b,c\n"unfinished', m.csvReadError],
    ]) {
      const result = runPython(code.python, file);
      expect(result.status).toBe(1);
      expect(result.stderr).toContain(error);
      expect(result.stdout).toBe("");
      expect(code.r).toContain(error);
    }
  }
});

test("Big5 and single-column files have no confirmed import recipe", () => {
  // Big5 bytes for the same three column names as the UTF-8 fixture.
  const big5 = Buffer.concat([
    Buffer.from("bfa4a5aba54ebd582ca4e9b4c12ca4f4b7c5", "hex"),
    Buffer.from("\n09007,113/01/01,18\n001,113/01/02,19"),
  ]);
  const single = "代碼\n09007\n001\n";
  const code = importExamples(checked, english)!.python;
  const wrongEncoding = runPython(code, big5);
  expect(wrongEncoding.stderr).toContain(english.csvReadError);
  expect(wrongEncoding.stdout).toBe("");
  expect(runPython(code, single).stderr).toContain(english.csvWidthError);
  expect(
    importExamples({ ...checked, encoding: "cp950", certain: false }, english),
  ).toBeUndefined();
  expect(
    importExamples(
      {
        ...checked,
        separator: null,
        certain: false,
        column_count: 1,
        positions: [1],
      },
      english,
    ),
  ).toBeUndefined();
});
