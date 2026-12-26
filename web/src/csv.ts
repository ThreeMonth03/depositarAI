import type { CsvLayout, CsvResourceContext } from "./generated/public-types";
import type { Messages } from "./locale-zh-tw";

export function rowMeaning(
  file: CsvResourceContext,
  descriptions: { name: string; text: string }[] | undefined,
  m: Messages,
) {
  const sentence = file.one_row;
  if (!sentence) return "";
  if (
    descriptions?.some(
      ({ name, text }) => name === file.name && text.includes(sentence),
    )
  )
    return "";
  return m.oneRow(sentence);
}

export function firstNames(file: CsvResourceContext, m: Messages) {
  const { columns, csv_layout } = file;
  const first = columns.slice(0, 3);
  const preview = m.columnNames + first.join(m.listSeparator);
  const rest = (csv_layout?.column_count ?? columns.length) - first.length;
  return rest ? m.moreColumns(preview, String(rest)) : preview;
}

export function columnPreview(file: CsvResourceContext, m: Messages) {
  const { csv_layout: layout, columns } = file;
  const shown = m.namesShown(columns.length);
  if (!layout) return { count: shown, names: columns };

  const { positions, column_count: total } = layout;
  const names: string[] = [];
  columns.forEach((column, index) => {
    if (positions[index] > (positions[index - 1] ?? 0) + 1) names.push("…");
    names.push(column);
  });
  if (positions.at(-1) !== total) names.push("…");
  const count = m.csvColumns(total);
  return {
    count: total === columns.length ? count : count + " · " + shown,
    names,
  };
}

const rEncoding = {
  "utf-8": "UTF-8",
  "utf-8-sig": "UTF-8-BOM",
  "utf-16": "UTF-16",
  "utf-16-le": "UTF-16LE",
  "utf-16-be": "UTF-16BE",
};

export function importExamples(
  layout: CsvLayout,
  columns: string[],
  m: Messages,
) {
  const { encoding, separator, header_line, column_count } = layout;
  if (
    !layout.certain ||
    !separator ||
    encoding === "cp950" ||
    encoding === "utf-32"
  )
    return undefined;
  const skip = String(header_line - 1);
  const width = String(column_count);
  const sep = JSON.stringify(separator);
  const positions = layout.positions.join(", ");
  const names = columns.map((name) => JSON.stringify(name)).join(", ");
  const changed = JSON.stringify(m.csvHeaderChanged);
  const limit = "5";
  const python = [
    "import csv",
    "from itertools import islice",
    "",
    `with open("data.csv", encoding="${encoding}", newline="") as f:`,
    `    for _ in range(${skip}):`,
    "        next(f)",
    `    reader = csv.reader(f, delimiter=${sep}, strict=True)`,
    "    header = next(reader, [])",
    `    if len(header) != ${width} or any(`,
    // The catalog joins lines in a quoted field, including adjacent Han.
    '        name not in (h, " ".join(h.splitlines()), ' +
      '"".join(h.splitlines()))',
    `        for h, name in zip((header[i - 1] for i in [${positions}]), ` +
      `[${names}])):`,
    `        raise ValueError(${changed})`,
    `    rows = list(islice(reader, ${limit}))`,
    `if len(rows) < 2 or any(len(row) != ${width} for row in rows):`,
    "    raise ValueError()",
    `print(f"${m.csvRows("{len(rows)}")}", header, rows)`,
  ].join("\n");
  const r = [
    'rows <- read.table("data.csv",',
    `    fileEncoding="${rEncoding[encoding]}",`,
    `    sep=${sep}, skip=${skip}, header=TRUE, quote='"', nrows=${limit},`,
    '    comment.char="", colClasses="character", na.strings=NULL,',
    "    fill=FALSE, check.names=FALSE, row.names=NULL,",
    "    blank.lines.skip=FALSE)",
    `if (ncol(rows) != ${width} ||` +
      ` !identical(names(rows)[c(${positions})], c(${names})))`,
    `    stop(${changed})`,
    "stopifnot(nrow(rows) >= 2)",
    `cat(sprintf("${m.csvRows("%d")}\\n", nrow(rows)))`,
    "print(rows)",
  ].join("\n");
  return { python, r };
}
