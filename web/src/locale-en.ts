import { inUnit } from "./duration";
import choices from "./generated/choices";
import limits from "./generated/limits";
import * as help from "./help/en";
import type { HelpFacts } from "./help/facts";
import { helpPage } from "./help/facts";
import type { Messages } from "./locale-zh-tw";
import { areaLabel } from "./map-area";
import type { NoticeCatalog } from "./search/notices";
import { noticeLabels, removedLimits, unsetChoices } from "./search/notices";

const secondFormat = new Intl.NumberFormat("en", {
  style: "unit",
  unit: "second",
  unitDisplay: "long",
});

const restoreSearch = "Search again · 1 question";
const undoChange = "Undo · 1 question";
const retrySearch = "Try this search again";

function retryDuration(value: number) {
  const divisor = value < 60 ? 1 : value < 3600 ? 60 : 3600;
  const unit = divisor === 3600 ? "hour" : divisor === 60 ? "minute" : "second";
  return inUnit("en", Math.ceil(value / divisor), unit);
}

function retryHint(value: number) {
  return ` Try again in about ${retryDuration(value)}.`;
}

function noticePeriod(value: string) {
  const [start, end = start] = value.split(" ");
  return start === end ? start : `${start}–${end}`;
}

function foldedGroups(unconfirmed: number, weaker: number, overlap = 0) {
  const others = unconfirmed - overlap;
  const noun = (count: number) => (count === 1 ? "dataset" : "datasets");
  const unsure = "with unconfirmed conditions";
  const group = `${String(weaker)} less relevant ${noun(weaker)}`;
  if (others) {
    const pending = `${String(others)} ${noun(others)} ${unsure}`;
    return weaker ? `${pending} and ${group}` : pending;
  }
  return overlap === weaker
    ? `${group} ${unsure}`
    : `${group}, ${String(overlap)} ${unsure}`;
}

// A notice never names the site.
const texts = () => en("", "");

const notices: NoticeCatalog = {
  off_topic: () =>
    "We didn’t search, because this didn’t look like a question about data. If you need data, name its topic, such as “river water quality”.",
  distress: () => texts().distressMessage,
  unsafe: () =>
    "We didn’t search, because the site can’t help with this request. If you need public data on the subject, name its topic, such as “traffic accidents”.",
  missing_topic: () =>
    "What kind of dataset are you looking for? For example, river water quality or climate observations.",
  conditions_omitted: ({ labels, explanation }) => {
    const names = removedLimits({ labels, explanation }).join(", ");
    if (names)
      return (
        `Removed the limit to ${names}. ` +
        `Results may still include ${names}.`
      );
    return (
      `Filters not applied: ${noticeLabels(labels, texts()).join(", ")}.` +
      (explanation === "unsupported" ? " This filter isn’t supported." : "")
    );
  },
  place_exclusion_unapplied: ({ labels }) =>
    `Filters not applied: ${noticeLabels(labels, texts()).join(", ")}. ${texts().exclusionUnsupported}`,
  searched_as_text: ({ labels }) => {
    const names = noticeLabels(labels, texts()).map((name) => `“${name}”`);
    return names.length > 1
      ? `${names.join(", ")} were only searched as text, not used as filters. To filter by them, use the filter bar.`
      : `${names[0]} was only searched as text, not used as a filter. To filter by it, use the filter bar.`;
  },
  range_corrected: ({ start, end }) =>
    `Changed the date range to ${start === end ? start : `${start}–${end}`}.`,
  calendar_converted: ({ value, date, inferred }) =>
    `Converted “${value}” to the Gregorian date ${date}.${inferred ? "" : " The month and day are read as Gregorian."}`,
  ambiguous_place: ({ value, options, codes }) => {
    const names = codes?.map(
      (code, index) => areaLabel(`county:${code}`, texts()) ?? options[index],
    );
    const places = (names ?? options).join(", ");
    return `“${value || "This area"}” can mean ${places}.`;
  },
  degraded: () =>
    "Search is busy. This time, we searched for your message as you typed it. No filters from it were applied, and there is no AI summary. To filter, use the filter bar.",
  plan_unavailable: () =>
    "This time, we searched for your message as you typed it. No filters from it were applied, and there is no AI summary. To filter, use the filter bar.",
  file_contents_unavailable: () =>
    "I can’t read or calculate values from the files. Open a dataset to view its original files.",
  preference_unapplied: () =>
    "Preferences weren’t applied as filters. Check them on the dataset page.",
  no_preferred_area_match: () =>
    "No result has confirmed coverage of the preferred area.",
  recency_order: () =>
    "Within each relevance group, results are ordered by latest coverage date, or latest update if no coverage date is available.",
  search_unchanged: () =>
    "This message didn’t change the search: the topic and the filters are the same as before. To look for something else, start a new search.",
  value_not_answered: () =>
    "Relevant datasets may contain the values you need. Open a dataset to check its original values.",
  lunar_time_unapplied: () =>
    "The lunar date filter wasn’t applied. Enter a Gregorian date or range.",
  direct_value_unavailable: () =>
    "I can’t answer or compare the values directly.",
  version_excluded: () =>
    "I excluded the specified version where the catalog identified it.",
  version_unconfirmed: () =>
    "The catalog doesn’t show which file is the version you asked for. Open the dataset to check its files.",
  version_unlinked: ({ value, date }) =>
    `File version ${date}: ${value}. The catalog has no link to this file.`,
};
const en = (site: string, siteTitle: string): Messages => ({
  siteName: site,
  siteTitle,
  notices,
  catalogSources: "Catalog sources",
  csvColumns: (n: number) => `${String(n)} ${n === 1 ? "column" : "columns"}`,
  namesShown: (n: number, partial?: boolean) =>
    `${partial ? "Only " : ""}${String(n)} ${n === 1 ? "name" : "names"} shown`,
  showColumns: (shown: number, total?: number) =>
    total === undefined
      ? `Show ${String(shown)} column ${shown === 1 ? "name" : "names"}`
      : shown === total
        ? `Show all columns (${String(total)})`
        : `Show ${String(shown)} of ${String(total)} columns`,
  readCsv: "How to read this file",
  csvSeparators: { ",": "comma", ";": "semicolon", "\t": "tab" },
  csvSettings: ({ separator, line, heading, position, big5, tentative }) => {
    const settings = [
      big5 && "Big5 encoding",
      separator && `a ${separator} as separator`,
    ].filter(Boolean);
    const maybe = tentative ? "probably " : "";
    const use = settings.length
      ? `${tentative ? "Try to import" : "Import"} it with ` +
        `${settings.join(" and ")}. `
      : "";
    return (
      `The column names are ${maybe}on line ${String(line)} of the file. ` +
      (position
        ? `“${heading}” is ${maybe}column ${String(position)}. `
        : `One of them is “${heading}”. `) +
      `${use}Codes that start with zero should be imported as text.` +
      (tentative ? "" : " The code below reads the file as data.csv.")
    );
  },
  csvRows: (count: string) =>
    `First ${count} rows, with the expected number of columns:`,
  csvHeadingCheck: "The column name differs from the card (card, file):",
  csvReadError:
    "The file can’t be read this way. Check that it is the file from the catalog.",
  csvWidthError:
    "The file has another number of columns than the catalog says.",
  csvShortError: "The file has fewer than two rows of data.",
  copyCode: (language: string) => `Copy ${language}`,
  codeCopied: "Copied",
  copyCodeByHand: "Copying failed. Select the code and copy it yourself.",
  csvExcerptLabel: "CSV field preview",
  matchingColumn: "Matching column: ",
  matchingColumns: (names: string[]) =>
    `Matching ${names.length === 1 ? "column" : "columns"}: ${names.join(", ")}`,
  fittingFile: "Matching file: ",
  fittingColumns: (names: string[]) =>
    `, ${names.length === 1 ? "column" : "columns"}: ${names.join(", ")}`,
  columnNames: "Column names: ",
  noLicence: "No licence listed",
  publisherPage: "Publisher’s page",
  publisherPageOf: (name) => `Publisher’s page: ${name}`,
  ownLicence: (text) => `Licence: ${text}`,
  fileCount: (count) =>
    `${String(count)}\u00a0${count === 1 ? "file" : "files"}`,
  resultFiles: "Files",
  datasetInfo: "Dataset information",
  comparison: {
    add: "Add to comparison",
    remove: "Remove from comparison",
    count: (count) => `${String(count)} of 3 selected`,
    more: "Add one more to compare",
    full: "You can compare up to 3",
    view: (count) => `Compare these ${String(count)}`,
    title: "Compare datasets",
    back: "Back to results",
    unknown: "Unknown",
    different: (fields) => `Different: ${fields}. `,
    incomplete: (fields) => `Missing information: ${fields}.`,
    allSame: "All displayed values match.",
    period: "Time coverage",
    sharedPeriod: "Shared period",
    commonDays: { label: "Days in common", none: "No day in common" },
    commonMonths: { label: "Months in common", none: "No month in common" },
    commonYears: { label: "Years in common", none: "No year in common" },
    missingPeriod: (names) => `No confirmed period for ${names}`,
    rowMeaning: "What one row means",
    invalidDate: "Update date couldn’t be read",
    noCsv: "No CSV listed",
    shared: "Column names shared with other datasets",
    noShared: "No shared column names in the preview",
    repeated:
      "Some columns have the same name, or names that differ only in capital letters.",
    version: "Version",
    identifier: "Dataset ID",
    save: "Download comparison (.txt)",
    notes: "My notes",
    saved: "Time of this download",
    noPreview: "No column preview",
    updated: "Updated in the catalog",
    scroll: "Scroll sideways to see all three datasets.",
  },
  aboutResults: "About these results",
  generalOrdering:
    "No model sorted these results, so a better match may be further down.",
  newFiltersPending: "New filters haven’t been applied.",
  noNewFilters: "No new filters were applied.",
  csvExcerpt: "CSV field preview",
  fileExcerpt: "File excerpt",
  goToOverview: "Go to AI summary",
  backToOverview: "Back to AI summary",
  overviewLoading: "Summarizing relevant datasets…",
  overviewNote: "Written by AI. It may be wrong. Check the sources.",
  sourceField: {
    title: "Source: Title",
    description: "Source: Description",
    publisher: "Source: Publisher",
    period: "Source: Period",
    place: "Source: Place",
    format: "Source: Format",
    filename: "Source: File name",
    column: "Source: Column names",
    excerpt: "Source: File excerpt",
  },
  overviewExpand: "Show full summary",
  overviewCollapse: "Show less",
  overviewRequest: "Generate AI summary",
  whereToLook: "Where to look",
  columnPosition: (name: string, position: number) =>
    `${name} (Column ${String(position)})`,
  overviewRetry: "Try again",
  overviewRetryNow: "You can try the AI summary again now.",
  overviewRetrying: "Writing the AI summary again.",
  weakerLabel: "Possible match",
  possibleMatches: "Possible matches",
  unlinkedFiles: "Files without a link",
  unnamedFile: "Unnamed file",
  descriptionCheck: "Description check",
  descriptionCheckOf: (title: string) =>
    `Description check: ${title} (opens in a new tab)`,
  cite: "Download citation",
  citationFailed: "Couldn’t download the citation. Try again.",
  download: "Download results list",
  downloadCitations: "Download citations (RIS)",
  keepSearch: `Keep for ${String(limits.searchMinutes)} more minutes`,
  extensionGranted: `Your search has ${String(limits.searchMinutes)} more minutes.`,
  extensionFull:
    "The site is too busy to keep your search longer. Please try again in a moment, or download the list.",
  extensionFailed: "We couldn’t confirm the extra time. Please try again.",
  extensionLimit: "You can’t extend this search again.",
  downloadBeforeExpiry: "You can still download the list.",
  resultsExpiring:
    `This search expires within ${inUnit(
      "en",
      limits.searchWarningSeconds / 60,
      "minute",
    )}. ` + "Its results and filters will then disappear.",
  copyLink: "Copy link",
  copyQuestion: "Copy question",
  copyQuestionByHand:
    "Copying didn’t work. Please select your question and copy it yourself.",
  openSourceCatalog: "Go to the original catalog",
  copySummary: "Copy summary with sources",
  copySummaryByHand:
    "Copying didn’t work. Please select the summary and copy it yourself.",
  copyCurrent: "Copy current search",
  copyDraft: "Copy this link",
  linkOmissions: (names) => `This question leaves out ${names}.`,
  linkTooLong: "The question is too long to copy.",
  linkEmpty: "There’s no question to copy.",
  searchWording: {
    separator: ", ",
    fileBreak: "; ",
    only: (name) => `only in ${name}`,
    near: (name) => `near ${name}`,
    since: (date) => `since ${date}`,
    through: (date) => `through ${date}`,
    date: (date) => date,
    range: (start, end) => `${start} to ${end}`,
    all: (names) => `both ${names}`,
    exclude: (names) => `excluding ${names}`,
    extensions: (names) => names,
    excludeExtensions: (names) => `excluding ${names}`,
  },
  linkCopied: "Copied. The link contains this question.",
  copyLinkByHand:
    "Your browser doesn’t let the site copy. Copy this link yourself:",
  conditionsUnknown: "We couldn’t confirm which filters were applied",
  lunarDate: "lunar date",
  omittedNames: {
    archive_format: "archive files",
    spreadsheet_format: "spreadsheets",
    editable_format: "editable documents",
    place: "area",
    壓縮檔: "archive files",
    中文: "Chinese",
    英文: "English",
    語言: "language",
  },
  omittedOperands: {
    place: (key: string) => areaLabel(key, texts()) ?? key,
    exclude_format: (value: string) => `exclude file format ${value}`,
    exclude_extension: (value: string) => `exclude file extension ${value}`,
    excluded_period: (value: string) => `exclude ${noticePeriod(value)}`,
    period: noticePeriod,
    period_before: (value: string) => `through ${value}`,
    period_after: (value: string) => `from ${value} onward`,
    excluded_period_before: (value: string) => `exclude dates through ${value}`,
    excluded_period_after: (value: string) =>
      `exclude dates from ${value} onward`,
    ...unsetChoices(
      choices.en.catalogNames,
      (phrase, name) =>
        `“${phrase}” (to filter by ${name.toLowerCase()}, use the ${name} button above the results)`,
    ),
  },
  locationExcluded: (label: string) => `exclude ${label}`,
  exclusionUnsupported:
    "Areas can’t be excluded yet. Results may include them.",
  onlyFilterUnavailable:
    "We can’t apply this filter right now, so there are no results. Please try again.",
  filterNotice: (label: string, explanation: string) =>
    `${label}. ${explanation}`,
  widerResults: "The list may include other places.",
  filtersOmitted: (label: string) => `Not applied: ${label}`,
  dismissOmission: (label: string) => `Dismiss notice: ${label}`,
  keptConditions: (label: string) => `Still applied: ${label}`,
  conditionsAdded: (label: string) => `Added: ${label}. `,
  conditionsRemoved: (label: string) => `Removed: ${label}. `,
  conditionsKept: (label: string) => `Kept: ${label}. `,
  conditionsUnchanged: (label: string) => `Filters unchanged: ${label}`,
  andMore: (label: string, count: number) =>
    `${label}, and ${String(count)} more`,
  searchedAsText: (text: string) => `${text} (searched as text)`,
  lunarQuery: (text: string) => `Lunar date searched as text: ${text}`,
  noConditionEvidence: (count: number) =>
    count === 1
      ? "The dataset doesn’t have enough information to confirm a match."
      : `None of the ${count} datasets have enough information to confirm a match.`,
  needConfirmation: (label: string) => ` Needs confirmation: ${label}.`,
  conditionReason: (label: string) => ` Reason: ${label}.`,
  fileVersion: (date: string) => `File version ${date}`,
  overview: "AI summary",
  overviewSource: (rank: number, title: string) => `Source ${rank}: ${title}`,
  checkedDetail: "Shows what we read in the file",
  cardDetails: "Details",
  labelled: (label: string, text: string) => `${label}: ${text}`,
  withNote: (text: string, note: string) => `${text} (${note})`,
  yearsInNames: "Years in file names",
  namesMention: (years: string) => `File names mention ${years}`,
  inferredLanguage: (label: string) => `${label} (inferred)`,
  showPossibleMatches: (
    count: number,
    unconfirmed?: number,
    overlap?: number,
  ) =>
    unconfirmed
      ? `Show ${foldedGroups(unconfirmed, count, overlap)}`
      : `Show ${count} more possible ${count === 1 ? "match" : "matches"}`,
  showUnconfirmedYears: (count: number) =>
    `Show ${String(count)} ${count === 1 ? "dataset" : "datasets"}` +
    " with no confirmed year",
  conditionsNotConfirmed: "Conditions not confirmed",
  areaNotConfirmed: "Not clear whether they cover this area",
  weakerReason: "These datasets are a looser match for your search.",
  exportUnavailable: "These results aren’t available for download.",
  exportTooLarge:
    "This list is too large to download. Add a filter to make it shorter.",
  exportFailed: "The download failed. Try again in a moment.",
  downloadFormat: (format: string) => `Download results list as ${format}`,
  duplicates: (count: number) =>
    `${count} duplicate ${count === 1 ? "dataset" : "datasets"}`,
  keywordSearchNotice:
    "Only the words you typed were compared. Some results may be missing.",
  resultDuration: (seconds: number) => `${seconds.toFixed(1)} sec`,
  mapResultCounts: (
    box: boolean,
    visible: number,
    unknown: number,
    town?: string,
  ) => {
    const area = box ? "the drawn area" : "the selected city or county";
    return `${visible} in ${town ?? area} · ${unknown} not clear`;
  },
  partFailed: "Part of this search didn’t work.",
  missingDataset: "Is a dataset missing here?",
  missingDatasetSubject: "A dataset that the search doesn’t find",
  catalogVersion: (version: string) => `Catalog version: ${version}`,
  searchReference: (code: string) =>
    `Please add what you were looking for. This reference can help us find the search while we keep our records: ${code}`,
  loadMoreResults: "Load more results",
  timeline: {
    summary: (count: number) =>
      `Compare time periods · ${String(count)} datasets`,
    missing: (count: number) => `Dates missing or unclear · ${String(count)}`,
  },
  endOfList: "That’s the end of the list.",
  noConfirmedConditions: "No results could be confirmed against the filters",
  unconfirmedConditions: "These results may match your filters",
  insufficientVisibleEvidence:
    "The results don’t have enough information to confirm a match.",
  openFileSource: "View source file",
  overviewReady: "AI summary is ready.",
  viewDataset: "View dataset",
  untitledDataset: "Untitled dataset",
  timeRelation: {
    covers: "covers your period",
    inside: "within your period",
    partial: "partial overlap",
  },
  formatReason: {
    archive: (format: string, declared: string) =>
      `${format} · the catalog says ${declared}`,
    conflict: (format: string, declared: string) =>
      `The catalog says ${declared}, the link suggests ${format}`,
    read: (format: string) => `Read as ${format}`,
  },
  areaMore: (first: string[], total: number) =>
    `${first.join(", ")} and ${String(total - first.length)}\u00a0more`,
  mappedArea: "Mapped area",
  showCoverage: "Show on a map",
  countiesTouched: "Counties touched",
  coverageUnavailable: "The map couldn’t load.",
  placeRelation: {
    town: "overlaps your area",
    nearby: "near your area",
    county_only: "county only",
    outside: "outside your area",
  },
  areaSource: {
    files: "from coordinates in the files",
    text: "from the title, the description or the tags",
  },
  calendarDate: (value: string) => {
    const [year, month, day] = value.split("-");
    if (!month) return year;
    const date = new Date(
      `${year}-${month.padStart(2, "0")}-${(day ?? "1").padStart(2, "0")}T00:00:00Z`,
    );
    if (!Number.isFinite(date.getTime())) return value;
    const options: Intl.DateTimeFormatOptions = {
      year: "numeric",
      month: "short",
      timeZone: "UTC",
    };
    if (day) options.day = "numeric";
    return new Intl.DateTimeFormat("en", options).format(date);
  },
  anyTime: "Any time",
  coverageMissingStart: (end: string) => `Through ${end} (start unspecified)`,
  coverageMissingEnd: (start: string) => `From ${start} (end unspecified)`,
  endsBy: (date: string) => `Through ${date}`,
  startsFrom: (date: string) => `From ${date}`,
  yearRange: (a: string, b: string) => `${a}–${b}`,
  dateRange: (a: string, b: string) => `${a} – ${b}`,
  coverageFromTitle: (label: string) => `${label} (from title)`,
  inferredSuffix: (names: string[]) =>
    names.length
      ? ` (includes inferred: ${names.join(", ")})`
      : " (includes inferred)",
  andJoin: " and ",
  andLongJoin: " and ",
  orJoin: " or ",
  formatAll: (values: string[]) => `Lists ${values.join(" and ")}`,
  formatAny: (values: string[]) => `Lists ${values.join(" or ")}`,
  formatNone: (value: string) => `Excludes ${value}`,
  extensionAll: (value: string) => `Has all extensions: ${value}`,
  extensionAny: (value: string) => `Has extension ${value}`,
  extensionNone: (value: string) => `Excludes extension ${value}`,
  extensionLabel: (value: string) => `Extension ${value}`,
  radiusLabel: (lon: number, lat: number, km: number) =>
    `Within ${km} km of ${lon}, ${lat}`,
  searchLimit: (radius: string) => `${radius} (the search limit)`,
  preferredPlace: (place: string) => `${place} (ranked first)`,
  timeOverlap: (label: string) => `Coverage overlaps ${label}`,
  excludeCatalog: (name: string) => `Exclude ${name.toLowerCase()}`,
  conditionNames: {
    time: "time",
    place: "area",
    formats: "format",
    extensions: "file extension",
  },
  timeGaps: {
    absent: "Coverage dates are missing",
    invalid: "Coverage dates couldn’t be read",
    partial: "Only one coverage date is listed",
    complete: "Coverage dates are too broad",
  },
  checkConditions: (names: string[]) =>
    `Unconfirmed: ${names.map((name) => name.toLowerCase()).join(", ")}`,
  someConditionsUnknown: "Some filters couldn’t be confirmed",
  timeTitleOnly: "The title’s year doesn’t confirm the period",
  placeMissing: "No area is listed that could be confirmed",
  placeFromText: "Only a place name is given, not where exactly",
  someFormatsMissing: "Some file formats are unknown",
  someExtensionsMissing: "Some file extensions are unknown",
  conditionMissing: (name: string) => `No ${name.toLowerCase()} is listed`,
  incompleteMetadata:
    "The description is incomplete, so some filters couldn’t be confirmed",
  goalCoverage: (label: string) => `covers ${label}`,
  unknownWork: (wanted: string) =>
    ". We can’t tell whether it " +
    wanted.replace(/\b(?:Lists|Excludes|Has) /g, (verb) => verb.toLowerCase()),
  sentenceEnd: (text: string) => `${text}.`,
  anyCoverage: "Any coverage dates",
  startYear: "Start year",
  endYear: "End year",
  anyStartYear: "Any start year",
  anyEndYear: "Any end year",
  includeFilter: "Include",
  excludeFilter: "Exclude",
  matchFormats: "Match",
  anyFormat: "Any format",
  allFormats: "All formats",
  facetMatches: (count: number, chosen: number) =>
    `${count ? String(count) : "No"} matching ` +
    `${count === 1 ? "option" : "options"}. ${String(chosen)} selected.`,
  searchOptions: (name: string) => `Search ${name.toLowerCase()} options`,
  selectionLimit: "You’ve reached the limit. Remove one first.",
  filters: "Filters",
  moreConditions: "More",
  timeFilter: "Time",
  formatFilter: "Format",
  goToResults: "Go to results",
  applyFilters: "Apply and search",
  finishFilter: "Apply or cancel your filter changes first.",
  relaxHint: "Try fewer filters:",
  removalExample: (label: string) => `Matches everything except “${label}”: `,
  topicOnly: (topic: string) => `Remove all filters and search for “${topic}”`,
  topicOnlyExample: "For example: ",
  matchingDatasets: (count: number) =>
    `${String(count)} ${count === 1 ? "dataset" : "datasets"}`,
  matchingWithout: (label: string, count: number, topic: string) =>
    `Remove “${label}”: then ${String(count)} ` +
    `${count === 1 ? "dataset mentions" : "datasets mention"} “${topic}”`,
  withoutFilter: (label: string, count: number, topic: string) =>
    `Remove “${label}”: ${String(count)} more ` +
    `${count === 1 ? "dataset" : "datasets"} for “${topic}”`,
  rephraseHint: "Try other words:",
  editQuery: "Edit search",
  removeQuotes: "Remove quotation marks",
  ...choices.en,
  adjustFilters: "Edit search filters",
  appliedFilters: "Applied filters",
  searchWords: "Search words",
  searchedWords: (words, translation) =>
    `Searched for “${words}” and “${translation}”`,
  yourWords: "Your words",
  translation: "Translation",
  translationUnavailable:
    "Your words couldn’t be translated this time. Datasets in the other language may be missing.",
  alsoLookedFor: "Also looked for",
  searchPreferredPlace: "Preferred place",
  missingPhrase: (phrase: string) =>
    `No title or description contains the exact phrase “${phrase}”.`,
  topicLabel: "Topic: ",
  andFilter: "and",
  detailSeparator: "; ",
  listSeparator: ", ",
  editTime: "Edit time filter",
  addTime: "Add time filter",
  relaxFilters: "Broaden your search",
  filterMode: (name: string) => `${name} filter`,
  selectedOptions: (name: string) => `Selected ${name.toLowerCase()} options`,
  conditionOptions: (name: string, exclude: boolean) =>
    `${name} options to ${exclude ? "exclude" : "include"}`,
  facetCount: (count: number) =>
    `${count} ${count === 1 ? "result" : "results"}`,
  modifyCondition: (label: string) => `Edit filter: ${label}`,
  removeCondition: (label: string) => `Remove filter: ${label}`,
  appliedCount: (count: number) => `${count} applied`,
  addCondition: (name: string) => `Add ${name.toLowerCase()} filter`,
  removeRelaxedCondition: (label: string) => `Remove ${label}`,
  noFacetOptions: "No matching options.",
  allFormatsSelected: "All available formats are selected.",
  filterBudget: "You’ve selected too many filters. Remove some of them.",
  anyYear: "Any year",
  resultCountGeneral: (count: number) => (count === 1 ? "result" : "results"),
  resultCountRelevant: (count: number) =>
    count === 1 ? "close match" : "close matches",
  resultCountConfirmed: (count: number) =>
    count === 1 ? "confirmed match" : "confirmed matches",
  resultWithMore: (
    label: string,
    count: number,
    hasPrimary: boolean,
    unconfirmed: number,
    overlap?: number,
  ) => {
    if (unconfirmed)
      return `${label}, plus ${foldedGroups(unconfirmed, count, overlap)}`;
    const noun = count === 1 ? "match" : "matches";
    const possible = `${String(count)} possible ${noun}`;
    return hasPrimary
      ? `${label} and ${possible}`
      : `${label}. Expand the list to see ${possible}`;
  },
  uncertainEmpty: (count?: number) => {
    const candidates = count
      ? `${String(count)} ${count === 1 ? "dataset" : "datasets"}`
      : "Some datasets";
    return `No confirmed matches. ${candidates} may match your filters.`;
  },
  noFilteredResults: "No results match these filters.",
  tryRemovingFilter: "No results match these filters. Try removing a filter.",
  noHelpfulRemoval: "No results match these filters. Try other search words.",
  fileBrowseVerificationUnavailable:
    "The catalog check couldn’t finish. Try again in a moment.",
  noResults: "No results found. Try a different search.",
  incompleteSearch:
    "Part of the search didn’t work, so there may still be matching datasets. Please try again.",
  noKeywordResults:
    "Only the search for words worked this time, and it found nothing. Please try again in a moment.",
  identityChanged: "Your browser’s access was renewed. Start a new search.",
  resetUnconfirmed:
    "We couldn’t confirm that the site deleted your previous search.",
  traceResetUnconfirmed:
    "We couldn’t confirm that sharing stopped or that the record was deleted. Withdraw the record again.",
  traceWithdrawalUnconfirmed:
    "We couldn’t confirm that sharing stopped. Try again before searching.",
  turnLimit: `You’ve reached the ${String(limits.searchQuestions)}-question limit. Start a new search.`,
  stoppedSent: "Stopped waiting. Your question may have reached the server.",
  checkReply: "Check for results",
  stoppedUnsent: "Stopped waiting.",
  previousSearchExpired:
    "Your previous search expired. You can send your saved question again.",
  sessionExpired: "This search expired. Start a new search.",
  turnUnavailable: "Your search started but didn’t finish.",
  turnNotAdmitted: "The site didn’t get your question. You can send it again.",
  replyUnknown: "We don’t know whether your question was answered.",
  turnResultMissing:
    "Your question was answered, but the site no longer has the answer.",
  overviewBusy: "AI summaries are busy.",
  overviewUnavailable: "No AI summary for this search.",
  overviewLost: "The AI summary was lost when you reloaded the page.",
  overviewFailed: "We couldn’t write the AI summary.",
  retryTrackingExhausted:
    "Automatic retries have ended. You can try this search again.",
  verificationRetryLater:
    "Browser verification couldn’t finish. Try again in a moment.",
  entryContractChanged:
    "The site is being updated, or it isn’t set up correctly. Try again in a few minutes.",
  searchOutOfSync:
    "This search expired or fell out of sync. Start a new search.",
  newSearchQuota: (seconds: number) =>
    "The limit for new searches has been reached." +
    retryHint(seconds) +
    ` You can still explore public data on ${site}.`,
  searchCapacity:
    "Too many searches are open at the moment. Please try again later.",
  requestRefused:
    "The site couldn’t accept this search. Reload the page and try again.",
  requestTooLarge: "Your question is too long. Shorten it and try again.",
  requestReference: (code: string) => ` (Reference ${code})`,
  searchesRunning:
    "Your earlier searches are still running. Try again when one of them has finished.",
  rateLimit: (seconds: number) =>
    "Too many searches in a short time." + retryHint(seconds),
  searchBusy: "Search is busy, so nothing has changed. Try again in a moment.",
  busyCatalog:
    "You can also download the catalog and search it on your computer",
  searchAnywayExpired:
    "“Search anyway” has expired. Enter your question again.",
  conditionExpired: "Your filters changed or expired. Start a new search.",
  invalidCondition:
    "This filter couldn’t be applied. Check what you changed, and try again.",
  invalidTimezone:
    "The site doesn’t know the time zone of your browser. Check the time zone of your device, and try again.",
  invalidQuery: "We couldn’t read that query. Edit it and try again.",
  invisibleCharacters:
    "Your question has an invisible character, which can come with pasted text. Type the question and try again.",
  sessionStoreUnavailable:
    "We couldn’t verify your search conversation. Start a new search when service returns. You can still see this conversation for now.",
  followUpUnavailable:
    "We couldn’t update your search. You still see your earlier results.",
  searchUnavailable: "We couldn’t complete your search. Try again later.",
  unreadableReply: "We couldn’t read the reply. Please start a new search.",
  searchDisconnected:
    "The connection dropped before we could confirm this search. Start a new search to reset your filters.",
  maintenance: "Search is unavailable for now. Please try again later.",
  maintenanceUntil: (time: string) =>
    `Search is down for maintenance. It should be back at ${time}.`,
  guestQuota: (hourly: boolean) =>
    hourly
      ? "You’ve reached the search limit for this hour."
      : "You’ve reached the search limit for now.",
  networkQuota: "Your network has reached its shared search limit.",
  siteQuota: "The site has reached its shared search limit.",
  retryHint,
  processStep: "How it was made",
  summarySources: {
    remarks: "From dataset notes: ",
    resource_description: "From the resource description: ",
    archived_extract: "From file contents: ",
  },
  namesOfFiles: "Files: ",
  fromFile: (name: string) => `About ${name}: `,
  traceRetention: (period: string) =>
    `The record is kept for up to ${period}. Until then, you can ask us to delete it.`,
  traceId: (id: string) => `Record ID: ${id}`,
  traceConsent: "I understand and agree to share a record of this search",
  traceReady: "You’re sharing a record of this search.",
  traceQueued: "This question is waiting to be saved.",
  traceCaptured: "Earlier questions were saved.",
  traceDisabled: "You haven’t shared a record of this search.",
  traceRevoked: "Sharing stopped.",
  traceSaveFailed:
    "Some records couldn’t be saved. Your search results are unaffected.",
  traceVisitorLimit: `Each network can share one search every ${String(limits.sharingHours)} hours, and yours already has. Your search continues without sharing.`,
  traceNotStarted:
    "Sharing is unavailable at the moment. Your search continues without it.",
  traceDeletionComplete: "Sharing stopped and the saved record was deleted.",
  traceDeletionPending:
    "Sharing stopped. Deletion is pending. Check again later.",
  traceDeletionPendingContact:
    "Sharing stopped. Deletion is pending. Contact the maintainers to check its status.",
  traceDeletionRetry:
    "Sharing stopped. We couldn’t delete the record yet. Try again.",
  traceDeletionContact:
    "Sharing stopped. We couldn’t confirm deletion. Contact the maintainers.",
  traceNeedsAttention: "Record needs attention",
  traceSharingOn: "Sharing is on",
  traceSharingSelected: "Sharing is selected",
  traceStatus: "Record status",
  helpImprove: "Help improve search",
  traceSummary: (operator?: string) =>
    `If you opt in, ${operator ?? "the operator of this site"} also saves the original words of your questions in this search and how the site handled them, to improve the results.`,
  traceWarning:
    "Questions are saved as typed. Don’t enter passwords or other secrets.",
  traceClose: "Close",
  traceFullDetails: "See Data and privacy",
  traceUnavailable: "Sharing is unavailable at the moment.",
  traceDeletionContactMissing:
    "Sharing is unavailable because this site has no contact address yet.",
  traceDidNotStart: "Sharing did not start.",
  traceDeleting: "Processing deletion request…",
  traceRetryWithdrawal: "Try again",
  traceWithdraw: "Stop sharing and delete this record",
  traceCheckDeletion: "Check deletion status",
  mapZoomIn: "Zoom in",
  mapZoomOut: "Zoom out",
  mapRegion: "Search area map",
  mapWorld: "World",
  mapTaiwan: "Taiwan",
  mapLeafletLicense: "Download Leaflet license",
  mapAttribution:
    " · Natural\u00a0Earth\u00a0· National Land Surveying and Mapping Center",
  mapCoordinateLegend: "Enter area coordinates (decimal degrees)",
  mapCoordinates: {
    west: "West longitude",
    south: "South latitude",
    east: "East longitude",
    north: "North latitude",
  },
  applyCoordinates: "Preview coordinates",
  choosePlace: (place) => `Choose ${place} and search again`,
  pickPlace: (name) => `Which place do you mean by “${name}”?`,
  chooseCounty: "Choose a city or county",
  chooseOption: "Select one",
  mapSelected: (area: string) => `Area selected: ${area}.`,
  mapInvalidArea: (max: number) =>
    `Each side must be ${max}° or less. The area can’t cross the antimeridian.`,
  mapVisibleTooLarge: (max: number) =>
    `The map shows too large an area. Each side must be ${String(max)}° or less. Zoom in and try again.`,
  mapCancelDraw: "Cancel drawing",
  mapDraw: "Draw area",
  useVisibleArea: "Use visible area",
  mapUnavailable:
    "The map couldn’t load. You can still choose a county or enter coordinates.",
  mapDrawHint: "Drag from one corner to the opposite corner on the map.",
  homeLink: `${siteTitle} home`,
  backToSearch: "Back to search",
  pageTopics: "Topics on this page",
  helpPage: (facts: Omit<HelpFacts, "site">) =>
    helpPage(help, { site, ...facts }),
  privacyTitle: "Data and privacy",
  queryLength: (max: number) => `Use ${max} characters or fewer.`,
  turnComplete: (text: string) => `Search complete. ${text}`,
  turnFound: (label: string) => `Found ${label}.`,
  turnConditionsUnapplied: (text: string) =>
    `${text} New filters haven’t been applied.`,
  searchAnyway: (query: string) => `Search for “${query}” anyway`,
  earlierSearchQuestion: (topic: string) =>
    `This seems to be about your earlier search for “${topic}”. To ask about its datasets, go back to that search first, then ask again. If you mean the current list, add “on this page” to your question.`,
  viewPrevious: "View previous results",
  viewNext: "View next results",
  undoChange,
  undoChangeLabel: (change: string) => `${undoChange} (${change})`,
  restoreSearch,
  restoreSearchLabel: (version: number, description: string) =>
    `${restoreSearch} (number ${String(version)}): ${description}`,
  restoredSearch: (description: string) =>
    `Back to the earlier search: ${description}`,
  earlierSearch: "Earlier search",
  resumedSearch:
    "The page was reloaded. You can go on asking, or go back to an earlier search.",
  reloadUnavailable: "We couldn’t load your search just now.",
  retryReload: "Try again",
  startNewSearch: "Start a new search",
  searchChanged:
    "This search has changed since you opened it here. Try again to load the latest version.",
  searchUpdated: "This is the latest version of your search.",
  replyRecovered:
    "This is the answer from before the reload. The text of your question isn’t kept.",
  earlierSearchUnavailable:
    "This search is no longer kept. Please enter it again.",
  unchangedWithHistory: `This message didn’t change the search. To use earlier filters, select “${restoreSearch}” beside them.`,
  previousResults: (label: string) => `Earlier results (${label})`,
  fillExample: (label: string) => `${label}: use this example`,
  literal: {
    label: "Search dataset titles and descriptions",
    resumedSearch: "You can return to an earlier search.",
    siteDescription: `Search ${site} datasets.`,
    linkCopied: "Link copied. It contains the words you searched for.",
    examples: ["water quality"],
  },
  searchExamples: [
    "Typhoon tracks",
    "River water quality in Taipei City, 2024, CSV only",
    "How many datasets are about water quality?",
  ],
  newSearch: "+ New search",
  explorePrefix: "Explore ",
  help: "Help",
  homeSubtitle: `Find open research data on ${site}.`,
  resultsUpdated: "Results updated",
  moreResultsLoaded: "Loaded more results",
  yourSearch: "Your search",
  stoppedWaiting: "Stopped waiting",
  editQuestion: "Edit your question",
  editThisQuestion: "Edit this question",
  emergency: "If you’re in danger, please call your local emergency number.",
  support:
    "It sounds like things are very hard right now. You don’t have to face this alone.",
  distressMessage:
    "It sounds like things are very hard right now. You don’t have to face this alone. People at these numbers are there to listen.",
  helpLines: [
    {
      number: "1925",
      label: "Ministry of Health and Welfare, day and night, free",
    },
    { number: "1995", label: "Lifeline, day and night in most places" },
    {
      number: "1980",
      label: "Teacher Chang, daytime and most evenings",
      hours: "opening hours",
    },
    { number: "119", label: "If you’re in danger right now" },
  ],
  lookingForDatasets: "I was looking for datasets",
  helpElsewhere:
    "These numbers work in Taiwan. If you’re somewhere else, please call your local emergency number.",
  helpNote:
    "If you or someone close to you needs to talk, you can call these numbers in Taiwan: 1925 (day and night, free), 1995 Lifeline or 1980 Teacher Chang. In immediate danger, call 119.",
  restartKeepQuestion: "Start a new search and keep your question",
  retrySearch,
  areaFilter: "Area",
  mapLoading: "Loading map…",
  selectMapAreaClear: "Clear area",
  withoutArea: "Search without this area",
  restoreArea: "Restore area",
  turnNewReply: "A new reply is available.",
  askAgent: "Or ask:",
  agentPlaceholder: (name: string) => `Ask “${name}”…`,
  answeredBy: (name: string) =>
    `Answered by “${name}”, not by the search for datasets.`,
  searchInstead: "Search for datasets instead",
  turnQuotes: (count: number) =>
    `A new reply quotes ${String(count)} ${count === 1 ? "passage" : "passages"} from the files.`,
  headingDetail: (detail: string) => `: ${detail}`,
  turnResults: "Search results",
  turnClarification: "Refine your search",
  turnReply: "Reply",
  followUpPlaceholder: "Ask a follow-up…",
  firstColumnsQuestion: "Which columns does the first dataset have?",
  editPreviousQuestion: "Edit previous question",
  editDraft: "Edit draft",
  searchPlaceholder: "What are you looking for?",
  composerRegion: "Dataset search",
  composerInput: "Search or ask a follow-up",
  skipSearch: "Skip to the search box",
  composerSubmit: "Search",
  exploreNewTab: `Explore ${site} (opens in a new tab)`,
  conversationRegion: "Search conversation",
  searchExamplesRegion: "Search examples",
  languageTarget: "中文",
  languageSwitch: "Switch to Chinese, 中文",
  languageLoadFailed: "Couldn’t load Chinese. Try again.",
  siteDescription: `Explore ${site} datasets by asking a question and following up.`,
  cancel: "Cancel",
  accessChecking: "Checking access…",
  accessWillSend: "We’ll send your question when the access check finishes.",
  accessNotSent: "Your question wasn’t sent.",
  accessUnavailable: "We couldn’t check access. Please try again shortly.",
  accessRecheck: "Check again",
  verifying: "Verifying your browser…",
  verificationDraftUnavailable:
    "We couldn’t save your search. Please enter it again after verification.",
  verificationContinue: "Continue to verification",
  verificationConditionsUnchanged: "Your filters stayed the same. ",
  verificationInterrupted: "Verify your browser again to start a new search.",
  verificationFailed:
    "We couldn’t verify your browser. Enable cookies and JavaScript, then try again.",
  verificationRetry: "Verify again",
  siteNotice: "Site announcement",
  noticeScheduled: "Scheduled maintenance",
  noticeDegraded: "Some features are off",
  noticeMore: "More",
  noticeLess: "Less",
  noticeDismiss: "Dismiss announcement",
  reconnectHint: "Checking the status of your search. Please wait.",
  busyHint: (delay, retry, attempts) =>
    `We’ll retry in about ${secondFormat.format(delay)} (attempt ${retry} of ${attempts}).`,
  progressReconnect: "Connection lost. Reconnecting…",
  progressBusy: "Search is busy",
  progressSearching: "Searching…",
  progressElapsed: (seconds) => `Elapsed time: ${seconds} s`,
  progressStop: "Stop waiting",
  progressDraft: "You can draft your next question while you wait.",
  progressKeepQuestion: "You can stop waiting and keep your question.",
  retryLater: (delay) =>
    `Choose “${retrySearch}” in about ${secondFormat.format(delay)}.`,
  retryNow: `You can now choose “${retrySearch}”.`,
  feedbackRetry: "We couldn’t send your feedback. Please try again.",
  feedbackHelpful: "Yes",
  feedbackNotHelpful: "No",
  feedbackQuestion: "Were these results helpful?",
  feedbackThanks: "Thank you for your feedback",
  feedbackReported: "Reported",
  feedbackIrrelevant: "Not relevant",
  mapBox: "Map selection",
  boxChange: (label, bounds) => `${label} (${bounds})`,
  mapBoxLongitudeRange:
    "West and east longitudes must be between −180° and 180°.",
  mapBoxLatitudeRange:
    "South and north latitudes must be between −90° and 90°.",
  mapBoxLongitudeOrder:
    "West longitude must be less than east longitude. The box must stay on one side of the antimeridian.",
  mapBoxLatitudeOrder: "South latitude must be less than north latitude.",
  mapBoxLongitudeSpan: (degrees) =>
    `West and east longitudes can differ by up to ${degrees}°.`,
  mapBoxLatitudeSpan: (degrees) =>
    `South and north latitudes can differ by up to ${degrees}°.`,
  township: (name, county) => `${name}, ${county}`,
  mapNearby: (name) => `${name} and nearby areas`,
  regionNorth: "Northern Taiwan",
  regionCentral: "Central Taiwan",
  regionSouth: "Southern Taiwan",
  regionEast: "Eastern Taiwan",
  regionIslands: "Outlying islands",
  regionWest: "Western Taiwan",
  regionNortheast: "Northeastern Taiwan",
  regionNorthwest: "Northwestern Taiwan",
  regionSoutheast: "Southeastern Taiwan",
  regionSouthwest: "Southwestern Taiwan",
  regionCentralSouth: "Central and southern Taiwan",
  counties: {
    "09007": "Lienchiang County",
    "09020": "Kinmen County",
    "10002": "Yilan County",
    "10004": "Hsinchu County",
    "10005": "Miaoli County",
    "10007": "Changhua County",
    "10008": "Nantou County",
    "10009": "Yunlin County",
    "10010": "Chiayi County",
    "10013": "Pingtung County",
    "10014": "Taitung County",
    "10015": "Hualien County",
    "10016": "Penghu County",
    "10017": "Keelung City",
    "10018": "Hsinchu City",
    "10020": "Chiayi City",
    "63000": "Taipei City",
    "64000": "Kaohsiung City",
    "65000": "New Taipei City",
    "66000": "Taichung City",
    "67000": "Tainan City",
    "68000": "Taoyuan City",
  },
});

export default en;
