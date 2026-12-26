import type { Card } from "./api/endpoints";
import { getMessages } from "./locale";
import type { Messages } from "./locale-zh-tw";
import { areaLabel } from "./map-area";
import { coverageLabel, languageLabel, valueLabel } from "./result-conditions";

export function datasetTitle(
  title: string,
  url: string | undefined,
  m: Messages,
) {
  return title.trim() || (url ? m.viewDataset : m.untitledDataset);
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

export function countyNames(counties: Card["coverage_counties"]) {
  return counties?.flatMap(
    (code) => areaLabel(`county:${code}`, getMessages()) ?? [],
  );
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
