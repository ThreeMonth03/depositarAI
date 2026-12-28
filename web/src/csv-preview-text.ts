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

export function matchingHeadings(file: CsvResourceContext, m: Messages) {
  const { columns, csv_layout: layout } = file;
  return file.matching_columns?.map((index) =>
    layout?.certain
      ? m.columnPosition(columns[index], layout.positions[index])
      : columns[index],
  );
}

export function columnPreview(file: CsvResourceContext, m: Messages) {
  const { csv_layout: layout, columns, matching_columns = [] } = file;
  const headings = matchingHeadings(file, m);
  if (!layout)
    return {
      count: m.namesShown(columns.length),
      names: columns,
      matches: matching_columns,
      headings,
    };

  const { positions, column_count: total } = layout;
  const names: string[] = [];
  const matches: number[] = [];
  columns.forEach((column, index) => {
    if (positions[index] > (positions[index - 1] ?? 0) + 1) names.push("…");
    if (matching_columns.includes(index)) matches.push(names.length);
    names.push(column);
  });
  if (positions.at(-1) !== total) names.push("…");
  const count = m.csvColumns(total);
  return {
    count:
      total === columns.length
        ? count
        : count + " · " + m.namesShown(columns.length, true),
    names,
    matches,
    headings,
  };
}

const rEncoding = {
  "utf-8": "UTF-8",
  "utf-8-sig": "UTF-8-BOM",
  "utf-16": "UTF-16",
  "utf-16-le": "UTF-16LE",
  "utf-16-be": "UTF-16BE",
};

export function importGuide(file: CsvResourceContext, m: Messages) {
  const layout = file.csv_layout;
  if (!layout) return undefined;
  const firstMatch = file.matching_columns?.[0];
  const index = firstMatch ?? 0;
  const heading = file.columns[index];
  const position = layout.positions[index];
  const match =
    firstMatch !== undefined && position ? { heading, position } : undefined;
  const examples = importExamples(layout, m, match);
  const text = m.csvSettings({
    separator: layout.separator && m.csvSeparators[layout.separator],
    line: layout.header_line,
    heading,
    position,
    big5: layout.encoding === "cp950",
    tentative: !examples,
  });
  return { text, examples };
}

export function importExamples(
  layout: CsvLayout,
  m: Messages,
  match?: { heading: string; position: number },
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
  const read = JSON.stringify(m.csvReadError);
  const mismatch = JSON.stringify(m.csvWidthError);
  const short = JSON.stringify(m.csvShortError);
  const limit = "5";
  const python = [
    "import csv",
    "from itertools import islice",
    "",
    "try:",
    `    with open("data.csv", encoding="${encoding}", newline="") as f:`,
    `        for _ in range(${skip}):`,
    "            next(f)",
    `        reader = csv.reader(f, delimiter=${sep}, strict=True)`,
    "        header = next(reader, [])",
    `        rows = list(islice(reader, ${limit}))`,
    "except (OSError, UnicodeError, csv.Error, StopIteration):",
    `    raise ValueError(${read}) from None`,
    `if any(len(row) != ${width} for row in [header, *rows]):`,
    `    raise ValueError(${mismatch})`,
    "if len(rows) < 2:",
    `    raise ValueError(${short})`,
    `print(f"${m.csvRows("{len(rows)}")}", header, rows)`,
  ];
  const r = [
    `failed <- ${read}`,
    'rows <- tryCatch(read.table("data.csv",',
    `    fileEncoding="${rEncoding[encoding]}",`,
    `    sep=${sep}, skip=${skip}, header=TRUE, quote='"', nrows=${limit},`,
    '    comment.char="", colClasses="character", na.strings=NULL,',
    "    fill=FALSE, check.names=FALSE, row.names=NULL,",
    "    blank.lines.skip=FALSE),",
    "    error=function(e) stop(failed))",
    `if (ncol(rows) != ${width}) stop(${mismatch})`,
    `if (nrow(rows) < 2) stop(${short})`,
    `cat(sprintf("${m.csvRows("%d")}\\n", nrow(rows)))`,
    "print(rows)",
  ];
  if (match) {
    const expected = JSON.stringify(match.heading);
    const check = JSON.stringify(m.csvHeadingCheck);
    python.push(
      `column = ${String(match.position - 1)}`,
      `expected = ${expected}`,
      "heading = header[column]",
      'if "".join(heading.split()) != "".join(expected.split()):',
      `    print(${check}, [expected, heading])`,
      "print(heading, [row[column] for row in rows])",
    );
    r.push(
      `column <- ${String(match.position)}`,
      `expected <- ${expected}`,
      "heading <- names(rows)[column]",
      'clean <- function(x) gsub("[[:space:]]", "", x)',
      "if (clean(heading) != clean(expected))",
      `    cat(${check}, expected, heading, "\\n")`,
      "print(heading)",
      "print(rows[[column]])",
    );
  }
  return { python: python.join("\n"), r: r.join("\n") };
}
