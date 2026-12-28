import type { Card, ResourceContext, ResourceLink } from "./api/endpoints";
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

export function formatMatch(card: Card, m: Messages) {
  const match = card.format_match;
  if (!match) return undefined;
  const { name, reason, format, declared } = match;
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

/** The previews come by ID. Show the ones that fit the search first. */
export function cardPreviews(card: Card) {
  return cardFiles(card).filter((file) => "resource_id" in file);
}

export function cardPeriod(card: Card, m: Messages) {
  const coverage = coverageLabel(card.temporal_coverage);
  const years = card.presentation?.filename_years;
  if (!years?.length) return { coverage };
  const names = years.join(m.listSeparator);
  return coverage
    ? { coverage: coverage + " · " + m.unconfirmedFileYears(names) }
    : { filename: m.filenameYears(names) };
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

export function cardArea(card: Card, m: Messages) {
  if (card.place_relation === "unknown") {
    const label = m.placeRelation.unknown;
    return { full: label, short: label };
  }
  const names = countyNames(card.coverage_counties, m);
  if (!names || (!names.length && card.coverage_counties?.length))
    return undefined;
  const full = names.join(m.listSeparator) || m.mappedArea;
  const short =
    names.length > 2
      ? m.areaMore(names.slice(0, 2).join(m.listSeparator), names.length - 2)
      : full;
  const relation = card.place_relation && m.placeRelation[card.place_relation];
  const suffix = relation ? " · " + relation : "";
  return { full: full + suffix, short: short + suffix };
}

export function datasetLanguage(card: Card, m: Messages) {
  if (card.language?.length)
    return card.language.map(languageLabel).join(m.listSeparator);
  if (card.inferred_language)
    return m.inferredLanguage(languageLabel(card.inferred_language));
  return undefined;
}

export function processingSteps(card: Card) {
  const { summary, process_step } = card.presentation ?? {};
  return summary?.source === "process_step" ? summary.text : process_step;
}
