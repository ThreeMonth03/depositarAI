import type { Card, ResourceContext, ResourceLink } from "./api/endpoints";
import type { CsvResourceContext } from "./generated/public-types";
import { getMessages } from "./locale";
import type { Messages } from "./locale-zh-tw";
import { areaLabel } from "./map-area";
import { coverageLabel, languageLabel, valueLabel } from "./result-conditions";

/** What a text calls a dataset. */
export function datasetName(title: string, m: Messages) {
  return title.trim() || m.untitledDataset;
}

/** What a text calls a file. */
export function fileName(name: string, m: Messages) {
  return name.trim() || m.unnamedFile;
}

/** The words of a link. Without a name, they say what it opens. */
export function datasetTitle(
  title: string,
  url: string | undefined,
  m: Messages,
) {
  if (url && !title.trim()) return m.viewDataset;
  return datasetName(title, m);
}

export function fileTitle(name: string, url: string | undefined, m: Messages) {
  // The search API writes this in place of a missing name.
  const label = name === "目錄未標示名稱" ? "" : name;
  if (url && !label.trim()) return m.openFileSource;
  return fileName(label, m);
}

/** The format of a file, unless its name already ends in it. */
export function addedFormat(name: string, format: string) {
  const text = name.trim().toLowerCase();
  if (!text.endsWith(format.toLowerCase())) return format;
  // "methods" doesn't end in ODS.
  const before = text.slice(0, text.length - format.length);
  return /[a-z0-9]$/.test(before) ? format : "";
}

/** Why a file has the chosen format although the catalog differs. */
export function formatMatch(card: Card, m: Messages) {
  const match = card.format_match;
  if (!match) return undefined;
  const { name, reason, declared } = match;
  const format =
    reason === "conflict" ? match.format : addedFormat(name, match.format);
  if (reason === "read" && !format) return undefined;
  return {
    name: fileName(name, m),
    text: m.formatReason[reason](format, declared ?? ""),
  };
}

/** Keep the ranked links in place, filling in previews by URL. */
export function cardFiles(card: Card) {
  const files = new Map<string, ResourceLink | ResourceContext>();
  for (const file of card.matched_resources ?? []) files.set(file.url, file);
  for (const file of card.resource_context) files.set(file.url, file);
  return [...files.values()];
}

export const hasFittingColumn = (
  file: ResourceLink | ResourceContext,
): file is CsvResourceContext =>
  "matching_columns" in file && Boolean(file.matching_columns?.length);

/** The file that fits best, and the first one with a column that fits. */
export function fittingFiles(card: Card) {
  const files = cardFiles(card);
  const best = card.matched_resources?.length ? files.slice(0, 1) : [];
  return [...new Set([...best, ...files.filter(hasFittingColumn).slice(0, 1)])];
}

/** The previews come by ID. Show the ones that fit the search first. */
export function cardPreviews(card: Card) {
  return cardFiles(card).filter((file) => "resource_id" in file);
}

// The search API copies an excerpt without signs that can't be printed, such
// as those of a font of its own, and with one blank in place of several.
const printed = (text: string) => text.replace(/[\s\p{C}]/gu, "");

/** The PDFs with the excerpt that stands in for the description. */
export function quotedFiles({ presentation, resource_context: files }: Card) {
  const { source, text = "" } = presentation?.summary ?? {};
  if (source !== "archived_extract") return [];
  const quote = printed(text);
  return files.filter(({ excerpt }) => excerpt && printed(excerpt) === quote);
}

/** The years in the names of the files, unless the period has all of them. */
export function otherYears({ presentation, temporal_coverage }: Card) {
  const years = presentation?.filename_years ?? [];
  const { status, start, end } = temporal_coverage;
  if (status !== "complete" || !start || !end) return years;
  const [first, last] = [start, end].map((day) => Number(day.slice(0, 4)));
  return years.every((year) => first <= year && year <= last) ? [] : years;
}

export function cardPeriod(card: Card, m: Messages) {
  const coverage = coverageLabel(card.temporal_coverage);
  const years = otherYears(card);
  if (!years.length) return { coverage };
  const names = years.join(m.listSeparator);
  return coverage
    ? { coverage: coverage + " · " + m.namesMention(names) }
    : { filename: m.labelled(m.yearsInNames, names) };
}

export function licenceText(
  licence: NonNullable<Card["licence"]>,
  m: Messages,
): string {
  if ("id" in licence) {
    const name = valueLabel("licence", licence.id);
    // A page that is still open after a release may not know the name.
    return name === licence.id ? m.ownLicence(name) : name;
  }
  // The words of a publisher don't always say that they are a licence.
  return m.ownLicence(licence.text);
}

/** Whether a note says that there is no file to open. */
export const lacksFiles = ({ notes, file_count: files, presentation }: Card) =>
  notes && files === (presentation?.missing_links?.length ?? 0);

export function noteText(
  note: NonNullable<Card["notes"]>[number],
  m: Messages,
) {
  // A newer site can have a note that this page has no text for.
  const texts: Partial<Record<string, Partial<Record<string, string>>>> =
    m.cardNotes;
  return texts[note.condition]?.[note.value];
}

export function countyNames(
  counties: Card["coverage_counties"],
  m = getMessages(),
) {
  return counties?.flatMap((code) => areaLabel(`county:${code}`, m) ?? []);
}

/** The counties of a dataset, and how they relate to the chosen town. */
export function cardArea(
  card: Pick<Card, "coverage_counties" | "place_relation">,
  m: Messages,
) {
  const { coverage_counties: counties, place_relation: relation } = card;
  const names = countyNames(counties, m);
  if (relation === "unknown" || !names || (!names.length && counties?.length))
    return undefined;
  const full = names.join(m.listSeparator) || m.mappedArea;
  const short =
    names.length > 2 ? m.areaMore(names.slice(0, 2), names.length) : full;
  return { full, short, relation: relation && m.placeRelation[relation] };
}

export function datasetLanguage(card: Card, m: Messages) {
  if (card.language?.length)
    return card.language.map(languageLabel).join(m.listSeparator);
  if (card.inferred_language)
    return m.inferred(languageLabel(card.inferred_language));
  return undefined;
}

export function processingSteps(card: Card) {
  const { summary, process_step } = card.presentation ?? {};
  return summary?.source === "process_step" ? summary.text : process_step;
}
