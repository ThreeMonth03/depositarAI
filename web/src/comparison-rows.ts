import { type Card, safeDatasetUrl } from "./api/endpoints";
import {
  cardPeriod,
  countyNames,
  datasetLanguage,
  lacksFiles,
  licenceText,
  noteText,
  processingSteps,
} from "./card-facts";
import { columnPreview } from "./csv-preview-text";
import type { Messages } from "./locale-zh-tw";
import { byCodeUnit, unknownFields, unknownLabel } from "./result-conditions";

function area(card: Card, m: Messages) {
  const names = countyNames(card.coverage_counties);
  if (!names) return undefined;
  if (names.length) return names.join(m.listSeparator);
  return card.coverage_counties?.length ? undefined : m.mappedArea;
}

function files(card: Card, m: Messages) {
  const note = card.notes?.find((n) => n.condition === "file_access");
  if (note) return noteText(note, m);
  if (card.file_count === undefined || lacksFiles(card)) return undefined;
  const count = m.fileCount(card.file_count);
  if (!card.presentation?.missing_links?.length) return count;
  return count + "\n" + m.missingFileLinks;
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
  const lines = card.resource_context.flatMap((file) => {
    if (file.format !== "CSV" || !file.one_row) return [];
    const name = file.name.trim() || m.unnamedFile;
    return [name + "\n" + file.one_row];
  });
  return lines.join("\n\n");
}

function csvPreview(card: Card, m: Messages) {
  const previews = card.resource_context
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
  const previews = card.resource_context.filter(
    (file) => file.format === "CSV",
  );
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
// A missing bound gives no evidence about the years beyond the stated date.
function declaredYears(card: Card) {
  const { status, source, start, end } = card.temporal_coverage;
  if (source === "title" || status !== "complete" || !start || !end)
    return undefined;
  return { start: start.slice(0, 4), end: end.slice(0, 4) };
}

function commonYears(cards: Card[], m: Messages) {
  const missing: string[] = [];
  const starts: string[] = [];
  const ends: string[] = [];
  for (const card of cards) {
    const period = declaredYears(card);
    if (!period) {
      missing.push(card.title.trim() || m.untitledDataset);
      continue;
    }
    starts.push(period.start);
    ends.push(period.end);
  }
  if (!starts.length || cards.length < 2) return undefined;
  if (missing.length)
    return m.comparison.missingPeriod(missing.join(m.listSeparator));
  const first = starts.reduce((a, b) => (a > b ? a : b));
  const last = ends.reduce((a, b) => (a < b ? a : b));
  if (first > last) return m.comparison.noCommonYear;
  if (first === last) return m.calendarDate(first);
  return m.yearRange(first, last);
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
    [m.areaFilter, (card) => area(card, m)],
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
  const years = commonYears(cards, m);
  if (years)
    rows.unshift({
      label: comparison.commonYears,
      values: [years],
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
  for (const file of [
    ...card.resource_context,
    ...(card.matched_resources ?? []),
  ]) {
    const url = safeDatasetUrl(file.url);
    if (url) links.set(url, file.name.trim() || m.unnamedFile);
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
      card.title.trim() || m.untitledDataset,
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
