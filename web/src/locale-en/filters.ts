import choices from "../generated/choices";
import type { filters as chinese } from "../locale-zh-tw/filters";

/** "Added CSV", but "Added: Excludes ZIP", which is no name. */
const named = (label: string) =>
  /\b(?:Excludes|From|Has|Lists|Through)\b/.test(label)
    ? `: ${label}`
    : ` ${label}`;

export const filters: typeof chinese = {
  newFiltersPending: "New filters haven’t been applied.",
  noNewFilters: "No new filters were applied.",
  conditionsUnknown: "We couldn’t confirm which filters were applied",
  lunarDate: "lunar date",
  onlyFilterUnavailable:
    "We can’t apply this filter right now, so there are no results. Please try again.",
  filterNotice: (label, explanation) => `${label}. ${explanation}`,
  widerResults: "The list may include other places.",
  filtersOmitted: (label) => `Not applied: ${label}`,
  keptConditions: (label) => `Still applied: ${label}`,
  conditionsAdded: (label) => `Added${named(label)}. `,
  conditionsRemoved: (label) => `Removed${named(label)}. `,
  conditionsKept: (label) => `Still filtering by${named(label)}. `,
  conditionsUnchanged: (label) => `Filters unchanged: ${label}`,
  andMore: (label, count) => `${label}, and ${String(count)} more`,
  searchedAsText: (text) => `${text} (searched as text)`,
  lunarQuery: (text) => `Lunar date searched as text: ${text}`,
  noConditionEvidence: (count) =>
    count === 1
      ? "The dataset doesn’t have enough information to confirm a match."
      : `None of the ${String(count)} datasets have enough information to confirm a match.`,
  needConfirmation: (label) => ` Needs confirmation: ${label}.`,
  conditionReason: (label) => ` Reason: ${label}.`,
  conditionsNotConfirmed: "Conditions not confirmed",
  areaNotConfirmed: "Not clear whether they cover this area",
  calendarDate: (value) => {
    const [year, month, ...days] = value.split("-");
    const [day = "1"] = days;
    if (!month) return year;
    const date = new Date(
      `${year}-${month.padStart(2, "0")}-${day.padStart(2, "0")}T00:00:00Z`,
    );
    if (!Number.isFinite(date.getTime())) return value;
    const options: Intl.DateTimeFormatOptions = {
      year: "numeric",
      month: "short",
      timeZone: "UTC",
    };
    if (days[0]) options.day = "numeric";
    return new Intl.DateTimeFormat("en", options).format(date);
  },
  anyTime: "Any time",
  coverageMissingStart: (end) => `Through ${end} (start unspecified)`,
  coverageMissingEnd: (start) => `From ${start} (end unspecified)`,
  endsBy: (date) => `Through ${date}`,
  startsFrom: (date) => `From ${date}`,
  yearRange: (a, b) => `${a}–${b}`,
  dateRange: (a, b) => `${a} – ${b}`,
  andJoin: " and ",
  andLongJoin: " and ",
  orJoin: " or ",
  formatAll: (values) => `Lists ${values.join(" and ")}`,
  formatAny: (values) => `Lists ${values.join(" or ")}`,
  formatNone: (value) => `Excludes ${value}`,
  extensionAll: (value) => `Has all extensions: ${value}`,
  extensionAny: (value) => `Has extension ${value}`,
  extensionNone: (value) => `Excludes extension ${value}`,
  extensionLabel: (value) => `Extension ${value}`,
  radiusLabel: (lon, lat, km) =>
    `Within ${String(km)} km of ${String(lon)}, ${String(lat)}`,
  searchLimit: (radius) => `${radius} (the search limit)`,
  preferredPlace: (place) => `${place} first`,
  timeOverlap: (label) => `Coverage overlaps ${label}`,
  excludeCatalog: (name) => `Exclude ${name.toLowerCase()}`,
  conditionNames: {
    time: "period",
    place: "place",
    formats: "format",
    extensions: "file extension",
  },
  timeGaps: {
    absent: "No dates given",
    invalid: "The dates couldn’t be read",
    partial: "Only a start or an end date is given",
    complete: "The dates are too broad",
  },
  checkConditions: (names) =>
    `Unconfirmed: ${names.map((name) => name.toLowerCase()).join(", ")}`,
  someConditionsUnknown: "Some filters couldn’t be confirmed",
  timeTitleOnly: "Only the title gives a year",
  yearsOutsidePeriod: (years) =>
    years.length === 1
      ? `A file name says ${years[0]}, but the data period doesn’t include it`
      : `File names say ${years.join(", ")}, but the data period doesn’t include them`,
  placeMissing: "No place is listed that could be confirmed",
  placeFromText: "Only a place name is given, not where exactly",
  someFormatsMissing: "Some file formats are unknown",
  someExtensionsMissing: "Some file extensions are unknown",
  conditionMissing: (name) => `No ${name.toLowerCase()} is listed`,
  incompleteMetadata:
    "The description is incomplete, so some filters couldn’t be confirmed",
  goalCoverage: (label) => `covers ${label}`,
  unknownTime: (label) => {
    const open = /^(?:From|Through) /.test(label);
    const dates = open ? label[0].toLowerCase() + label.slice(1) : label;
    return `, so we can’t tell whether it has data ${open ? "" : "from "}${dates}`;
  },
  unknownWork: (wanted) =>
    ", so we can’t tell whether it " +
    wanted.replace(/\b(?:Lists|Excludes|Has) /g, (verb) => verb.toLowerCase()),
  sentenceEnd: (text) => `${text}.`,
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
  facetMatches: (count, chosen) =>
    `${count ? String(count) : "No"} matching ` +
    `${count === 1 ? "option" : "options"}. ${String(chosen)} selected.`,
  searchOptions: (name) => `Search ${name.toLowerCase()} options`,
  selectionLimit: "You’ve reached the limit. Remove one first.",
  filters: "Filters",
  moreConditions: "More",
  timeFilter: "Period",
  formatFilter: "Format",
  goToResults: "Go to results",
  applyFilters: "Apply and search",
  finishFilter: "Apply or cancel your filter changes first.",
  chooseValue: "Choose at least one.",
  chooseYear: "Choose a start or an end year.",
  relaxHint: "Try fewer filters:",
  removalExample: (label) => `Matches everything except “${label}”: `,
  topicOnly: (topic) => `Only “${topic}”`,
  topicOnlyCount: (topic, count) =>
    `Only “${topic}”: ${String(count)} ${count === 1 ? "dataset" : "datasets"}`,
  topicOnlyExample: "For example: ",
  matchingWithout: (label, count) =>
    `Remove “${label}”: ${String(count)} ${count === 1 ? "dataset" : "datasets"}`,
  withoutFilter: (label, count) => `Remove “${label}”: ${String(count)} more`,
  editQuery: "Try other words",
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
  missingPhrase: (phrase) =>
    `No title or description contains the exact phrase “${phrase}”.`,
  topicLabel: "Topic: ",
  detailSeparator: "; ",
  listSeparator: ", ",
  editTime: "Edit period filter",
  addTime: "Add period filter",
  relaxFilters: "Broaden your search",
  filterMode: (name) => `${name} filter`,
  selectedOptions: (name) => `Selected ${name.toLowerCase()} options`,
  conditionOptions: (name, exclude) =>
    `${name} options to ${exclude ? "exclude" : "include"}`,
  facetCount: (count) =>
    `${String(count)} ${count === 1 ? "result" : "results"}`,
  modifyCondition: (label) => `Edit filter: ${label}`,
  removeCondition: (label) => `Remove filter: ${label}`,
  addCondition: (name) => `Add ${name.toLowerCase()} filter`,
  removeRelaxedCondition: (label) => `Remove “${label}”`,
  noFacetOptions: "No matching options.",
  allFormatsSelected: "All available formats are selected.",
  filterBudget: "You’ve selected too many filters. Remove some of them.",
};
