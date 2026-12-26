import type { Card } from "./api/endpoints";
import {
  countyNames,
  datasetLanguage,
  lacksFiles,
  licenceText,
  noteText,
} from "./card-facts";
import { columnPreview } from "./csv";
import type { Messages } from "./locale-zh-tw";
import { byCodeUnit, coverageLabel } from "./result-conditions";

function period(card: Card, m: Messages) {
  const coverage = coverageLabel(card.temporal_coverage);
  const years = card.presentation?.filename_years;
  if (coverage || !years?.length) return coverage;
  return m.filenameYears(years.join(m.listSeparator));
}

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
  const fields: [string, (card: Card) => string | undefined][] = [
    [comparison.period, (card) => period(card, m)],
    [m.areaFilter, (card) => area(card, m)],
    [m.resultFiles, (card) => files(card, m)],
    [
      m.formatFilter,
      (card) => byCodeUnit(card.resource_formats).join(m.listSeparator),
    ],
    [
      catalogNames.licence,
      (card) => (card.licence ? licenceText(card.licence, m) : undefined),
    ],
    [catalogNames.publisher, (card) => card.organization_title.trim()],
    [catalogNames.language, (card) => datasetLanguage(card, m)],
    [comparison.updated, (card) => updated(card, m)],
  ];
  if (cards.some((card) => csvPreview(card, m)))
    fields.push([m.csvExcerpt, (card) => csvPreview(card, m)]);

  const rows = fields.map(([label, read]) => {
    const cells = cards.map((card) => read(card)?.trim());
    const known = cells.filter(Boolean);
    const values = cells.map((value) => value || comparison.unknown);
    const same = values.every((value) => value === values[0]);
    return {
      label,
      values,
      same,
      incomplete: known.length < cells.length,
      different: new Set(known).size > 1,
    };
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
