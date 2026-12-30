import type { CsvResourceContext } from "./generated/public-types";
import type { Messages } from "./locale-zh-tw";

export function rowMeaning(
  file: CsvResourceContext,
  descriptions: { name: string; text: string }[] | undefined,
) {
  const sentence = file.one_row;
  if (!sentence) return "";
  if (
    descriptions?.some(
      ({ name, text }) => name === file.name && text.includes(sentence),
    )
  )
    return "";
  return sentence;
}

export function firstNames(file: CsvResourceContext, m: Messages) {
  const { columns, csv_layout: layout } = file;
  const first = columns.slice(0, 3);
  const total = layout?.column_count ?? columns.length;
  const end = total > first.length ? "…" : "";
  return m.columnNames + first.join(m.listSeparator) + end;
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

/** What to set when opening a file that isn't in UTF-8 with commas. */
export function layoutNote(file: CsvResourceContext, m: Messages) {
  if (!file.csv_layout) return "";
  const { encoding, separator, header_line, certain } = file.csv_layout;
  const note = m.unusualCsv(encoding === "cp950", separator, header_line);
  return note && !certain ? m.inferred(note) : note;
}
