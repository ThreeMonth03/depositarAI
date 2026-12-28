import { type Card, safeDatasetUrl } from "./api/endpoints";
import {
  cardArea,
  cardFiles,
  cardPeriod,
  cardPreviews,
  datasetLanguage,
  datasetName,
  fileName,
  lacksFiles,
  licenceText,
  noteText,
  processingSteps,
} from "./card-facts";
import { columnPreview } from "./csv-preview-text";
import type { Messages } from "./locale-zh-tw";
import {
  boundaryDay,
  byCodeUnit,
  unknownFields,
  unknownLabel,
} from "./result-conditions";

function files(card: Card, m: Messages) {
  const note = card.notes?.find((n) => n.condition === "file_access");
  if (note) return noteText(note, m);
  if (card.file_count === undefined || lacksFiles(card)) return undefined;
  const count = m.fileCount(card.file_count);
  const unlinked = card.presentation?.missing_links ?? [];
  if (!unlinked.length) return count;
  const names = unlinked.map((name) => fileName(name, m));
  return (
    count + "\n" + m.labelled(m.unlinkedFiles, names.join(m.listSeparator))
  );
}

function missingColumns(card: Card, m: Messages) {
  const note = card.notes?.find((n) => n.condition === "file_access");
  if (note) return noteText(note, m);
  if (card.file_count === 0) return m.cardNotes.file_access.none;
  if (card.resource_formats.includes("CSV")) return m.comparison.noPreview;
  if (card.resource_formats.length) return m.comparison.noCsv;
  return undefined;
}

function columnList(names: string[], separator: string) {
  return names
    .map((name) =>
      name.includes(separator) || name.includes('"')
        ? '"' + name.replaceAll('"', '""') + '"'
        : name,
    )
    .join(separator);
}

function rowStatements(card: Card, m: Messages) {
  const lines = cardPreviews(card).flatMap((file) => {
    if (file.format !== "CSV" || !file.one_row) return [];
    return [fileName(file.name, m) + "\n" + file.one_row];
  });
  return lines.join("\n\n");
}

function csvPreview(card: Card, m: Messages) {
  const previews = cardPreviews(card)
    .filter((file) => file.format === "CSV")
    .map((file) => {
      const { count, names } = columnPreview(file, m);
      const columns = columnList(names, m.listSeparator);
      const keys = file.columns.map((name) =>
        name.normalize("NFKC").toLowerCase(),
      );
      const warning = new Set(keys).size < keys.length && m.comparison.repeated;
      const text = [file.name.trim(), count, columns, warning]
        .filter(Boolean)
        .join("\n");
      return { text, columns: file.columns };
    });
  if (!previews.length) return undefined;
  return {
    text: previews.map(({ text }) => text).join("\n\n"),
    key: JSON.stringify(previews),
  };
}

/** Count a label once per dataset, even when several files repeat it. */
function sharedFields(cards: Card[]) {
  const seen = new Set<string>();
  const shared = new Set<string>();
  for (const card of cards) {
    const names = new Set(
      card.resource_context
        .filter(({ format }) => format === "CSV")
        .flatMap(({ columns }) => columns),
    );
    for (const name of names) {
      if (seen.has(name)) shared.add(name);
      seen.add(name);
    }
  }
  return shared;
}

function sharedPreview(card: Card, shared: Set<string>, m: Messages) {
  const previews = cardPreviews(card).filter((file) => file.format === "CSV");
  if (!previews.length) return undefined;
  const lines = previews.flatMap(({ name, columns }) => {
    const names = columns.filter((column) => shared.has(column));
    if (!names.length) return [];
    return [
      [name.trim(), columnList(names, m.listSeparator)]
        .filter(Boolean)
        .join("\n"),
    ];
  });
  return lines.join("\n\n") || m.comparison.noShared;
}

function updated(card: Card, m: Messages) {
  const date = card.metadata_modified?.trim().slice(0, 10);
  if (!date || !/^\d{4}-\d{2}-\d{2}$/.test(date)) return undefined;
  const parsed = new Date(date);
  if (!Number.isFinite(parsed.getTime())) return undefined;
  if (parsed.toISOString().slice(0, 10) !== date) return undefined;
  return m.calendarDate(date);
}

// The API validates endpoints and their order before marking a period complete.
// A missing bound gives no evidence about the time beyond the stated date.
function declaredPeriod(card: Card) {
  const { status, source, start, end } = card.temporal_coverage;
  if (source === "title" || status !== "complete" || !start || !end)
    return undefined;
  const units = Math.min(start.split("-").length, end.split("-").length);
  // "2021", "2021-03" or "2021-03-14"
  const width = 1 + 3 * units;
  return {
    first: boundaryDay(start, false).slice(0, width),
    last: boundaryDay(end, true).slice(0, width),
  };
}

function commonUnit(width: number, m: Messages) {
  if (width === 4) return m.comparison.commonYears;
  if (width === 7) return m.comparison.commonMonths;
  return m.comparison.commonDays;
}

function commonPeriod(cards: Card[], m: Messages) {
  const { comparison } = m;
  const missing: string[] = [];
  const periods = [];
  for (const card of cards) {
    const period = declaredPeriod(card);
    if (period) periods.push(period);
    else missing.push(datasetName(card.title, m));
  }
  if (!periods.length || cards.length < 2) return undefined;
  if (missing.length)
    return {
      label: comparison.sharedPeriod,
      value: comparison.missingPeriod(missing.join(m.listSeparator)),
    };

  const width = Math.min(...periods.map((period) => period.first.length));
  const starts = periods.map((p) => p.first.slice(0, width));
  const ends = periods.map((p) => p.last.slice(0, width));
  const first = starts.reduce((a, b) => (a > b ? a : b));
  const last = ends.reduce((a, b) => (a < b ? a : b));
  const unit = commonUnit(width, m);
  if (first > last) return { label: unit.label, value: unit.none };
  if (first === last)
    return { label: unit.label, value: m.calendarDate(first) };
  const value =
    width === 4
      ? m.yearRange(first, last)
      : m.dateRange(m.calendarDate(first), m.calendarDate(last));
  return { label: unit.label, value };
}

type Row = {
  label: string;
  values: string[];
  same: boolean;
  incomplete: boolean;
  different: boolean;
  spansColumns?: boolean;
};

/** Compare the displayed facts, keeping the order within each group. */
export function comparisonRows(cards: Card[], m: Messages): Row[] {
  const { comparison, catalogNames } = m;
  type Read = (
    card: Card,
  ) => string | { text: string; key: string } | undefined;
  const fields: [string, Read, ((card: Card) => string | undefined)?][] = [
    [
      comparison.period,
      (card) => {
        const { coverage, filename } = cardPeriod(card, m);
        return coverage ?? filename;
      },
      (card) => m.timeGaps[card.temporal_coverage.status],
    ],
    [
      m.areaFilter,
      (card) => {
        const area = cardArea(card, m);
        return area?.relation
          ? m.withNote(area.full, area.relation)
          : area?.full;
      },
    ],
    [m.resultFiles, (card) => files(card, m)],
    [
      m.formatFilter,
      (card) => byCodeUnit(card.resource_formats).join(m.listSeparator),
    ],
    [
      catalogNames.licence,
      (card) => (card.licence ? licenceText(card.licence, m) : undefined),
      (card) => (card.licence === null ? m.noLicence : undefined),
    ],
    [catalogNames.publisher, (card) => card.organization_title.trim()],
    [catalogNames.language, (card) => datasetLanguage(card, m)],
    [
      comparison.updated,
      (card) => updated(card, m),
      (card) =>
        card.metadata_modified?.trim() ? comparison.invalidDate : undefined,
    ],
    [comparison.rowMeaning, (card) => rowStatements(card, m)],
    [
      m.csvExcerpt,
      (card) => csvPreview(card, m),
      (card) => missingColumns(card, m),
    ],
  ];
  if (cards.some(processingSteps))
    fields.push([m.processStep, processingSteps]);
  const shared = sharedFields(cards);
  if (shared.size)
    fields.push([
      comparison.shared,
      (card) => sharedPreview(card, shared, m),
      (card) => missingColumns(card, m),
    ]);
  const rows: Row[] = fields.flatMap(([label, read, reason]) => {
    const facts = cards.map(read);
    const cells = facts.map((field) =>
      typeof field === "string" ? field.trim() : field?.text,
    );
    const known = facts
      .map((field) => (typeof field === "string" ? field.trim() : field?.key))
      .filter(Boolean);
    const blanks = cards.map((card, i) =>
      cells[i] ? undefined : (reason?.(card) ?? comparison.unknown),
    );
    const differentReasons = new Set(blanks.filter(Boolean)).size > 1;
    if (!differentReasons && !known.length) return [];
    const values = cells.map(
      (value, i) =>
        value || (differentReasons && blanks[i]) || comparison.unknown,
    );
    const different = new Set(known).size > 1;
    const same = !different && values.every((value) => value === values[0]);
    return [
      {
        label,
        values,
        same,
        incomplete: known.length < cells.length,
        different,
      },
    ];
  });
  rows.sort((a, b) => Number(a.same) - Number(b.same));
  const period = commonPeriod(cards, m);
  if (period)
    rows.unshift({
      label: period.label,
      values: [period.value],
      spansColumns: true,
      same: false,
      incomplete: false,
      different: false,
    });
  return rows;
}

export function comparisonDescription(rows: Row[], m: Messages) {
  const { comparison, listSeparator } = m;
  const different: string[] = [];
  const incomplete: string[] = [];
  for (const row of rows) {
    if (row.incomplete) incomplete.push(row.label);
    if (row.different) different.push(row.label);
  }
  if (!rows.length) return comparison.unknown;
  return (
    [
      different.length && comparison.different(different.join(listSeparator)),
      incomplete.length &&
        comparison.incomplete(incomplete.join(listSeparator)),
    ]
      .filter(Boolean)
      .join("")
      .trim() || comparison.allSame
  );
}

function fileLinks(card: Card, m: Messages) {
  const links = new Map<string, string>();
  for (const file of cardFiles(card)) {
    const url = safeDatasetUrl(file.url);
    if (url) links.set(url, fileName(file.name, m));
  }
  return Array.from(links, ([url, name]) => `${name}\n  ${url}`);
}

/** Keep the table and its links readable offline. */
export function comparisonNotes(
  chosen: { card: Card; weak: boolean }[],
  rows: Row[],
  m: Messages,
  saved: string,
) {
  const facts = rows.filter((row) => !row.spansColumns);
  const summary = rows
    .filter((row) => row.spansColumns)
    .map(({ label, values }) => `${label}\n  ${values[0]}`);
  const sections = chosen.map(({ card, weak }, index) => {
    const lines = [
      datasetName(card.title, m),
      safeDatasetUrl(card.url),
      `${m.comparison.identifier} ${card.dataset_id}`,
      card.citation?.doi && `DOI ${card.citation.doi}`,
      card.citation?.version &&
        `${m.comparison.version} ${card.citation.version}`,
      weak && m.weakerLabel,
      card.condition_status === "unknown" && unknownLabel(unknownFields(card)),
      ...facts.map(
        ({ label, values }) =>
          `${label}\n  ${values[index].replaceAll("\n", "\n  ")}`,
      ),
      ...fileLinks(card, m),
      m.comparison.notes,
      "________________________",
    ];
    return lines.filter(Boolean).join("\n");
  });
  return (
    [
      m.comparison.title,
      m.comparison.saved + " " + saved,
      ...summary,
      ...sections,
    ].join("\n\n") + "\n"
  );
}
