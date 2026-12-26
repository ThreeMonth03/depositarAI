import type { Card } from "./api/endpoints";
import {
  cardPeriod,
  countyNames,
  datasetLanguage,
  lacksFiles,
  licenceText,
  noteText,
} from "./card-facts";
import { columnPreview } from "./csv";
import type { Messages } from "./locale-zh-tw";
import { byCodeUnit } from "./result-conditions";

function area(card: Card, m: Messages) {
  const names = countyNames(card.coverage_counties);
  if (!names) return undefined;
  if (names.length) return names.join(m.listSeparator);
  return card.coverage_counties?.length ? undefined : m.mappedArea;
}

function files(card: Card, m: Messages) {
  const note = card.notes?.find(({ condition }) => condition === "file_access");
  if (note) return noteText(note, m);
  if (card.file_count === undefined || lacksFiles(card)) return undefined;
  const count = m.fileCount(card.file_count);
  if (!card.presentation?.missing_links?.length) return count;
  return count + "\n" + m.missingFileLinks;
}

function missingColumns(card: Card, m: Messages) {
  const note = card.notes?.find(({ condition }) => condition === "file_access");
  if (note) return noteText(note, m);
  if (card.file_count === 0) return m.cardNotes.file_access.none;
  if (card.resource_formats.includes("CSV")) return m.comparison.noPreview;
  if (card.resource_formats.length) return m.comparison.noCsv;
  return undefined;
}

function csvPreview(card: Card, m: Messages) {
  return card.resource_context
    .filter((file) => file.format === "CSV")
    .map((file) => {
      const { count, names } = columnPreview(file, m);
      return [file.name.trim(), count, names.join(m.listSeparator)]
        .filter(Boolean)
        .join("\n");
    })
    .join("\n\n");
}

function updated(card: Card, m: Messages) {
  const date = card.metadata_modified?.trim().slice(0, 10);
  if (!date || !/^\d{4}-\d{2}-\d{2}$/.test(date)) return undefined;
  const parsed = new Date(date);
  if (!Number.isFinite(parsed.getTime())) return undefined;
  if (parsed.toISOString().slice(0, 10) !== date) return undefined;
  return m.calendarDate(date);
}

/** Compare the displayed facts, keeping the order within each group. */
export function comparisonRows(cards: Card[], m: Messages) {
  const { comparison, catalogNames } = m;
  type Read = (card: Card) => string | undefined;
  const fields: [string, Read, Read?][] = [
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
    [
      m.csvExcerpt,
      (card) => csvPreview(card, m),
      (card) => missingColumns(card, m),
    ],
  ];
  const rows = fields.flatMap(([label, read, reason]) => {
    const cells = cards.map((card) => read(card)?.trim());
    const known = cells.filter(Boolean);
    const blanks = cards.map((card, i) =>
      cells[i] ? undefined : (reason?.(card) ?? comparison.unknown),
    );
    const differentReasons = new Set(blanks.filter(Boolean)).size > 1;
    if (label === m.csvExcerpt && !differentReasons && !known.length) return [];
    const values = cells.map(
      (value, i) =>
        value || (differentReasons && blanks[i]) || comparison.unknown,
    );
    const same = values.every((value) => value === values[0]);
    return [
      {
        label,
        values,
        same,
        incomplete: known.length < cells.length,
        different: new Set(known).size > 1,
      },
    ];
  });
  return rows.sort((a, b) => Number(a.same) - Number(b.same));
}

export function comparisonDescription(
  rows: ReturnType<typeof comparisonRows>,
  m: Messages,
) {
  const { comparison, listSeparator } = m;
  const different: string[] = [];
  const incomplete: string[] = [];
  for (const row of rows) {
    if (row.incomplete) incomplete.push(row.label);
    if (row.different) different.push(row.label);
  }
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
