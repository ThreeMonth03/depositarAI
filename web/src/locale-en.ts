import { inUnit } from "./duration";
import choices from "./generated/choices";
import limits from "./generated/limits";
import type { Messages } from "./locale-zh-tw";
import type { NoticeCatalog } from "./search/notices";
import { noticeLabels, unsetChoices } from "./search/notices";

const secondFormat = new Intl.NumberFormat("en", {
  style: "unit",
  unit: "second",
  unitDisplay: "long",
});

const retrySearch = "Try this search again";

function duration(value: number) {
  const divisor = value % 3600 === 0 ? 3600 : value % 60 === 0 ? 60 : 1;
  const unit = divisor === 3600 ? "hour" : divisor === 60 ? "minute" : "second";
  return inUnit("en", value / divisor, unit);
}

function retryDuration(value: number) {
  const divisor = value < 60 ? 1 : value < 3600 ? 60 : 3600;
  const unit = divisor === 3600 ? "hour" : divisor === 60 ? "minute" : "second";
  return inUnit("en", Math.ceil(value / divisor), unit);
}

function noticePeriod(value: string) {
  const [start, end = start] = value.split(" ");
  return start === end ? start : `${start}–${end}`;
}

// A notice never names the site.
const texts = () => en("");

const notices: NoticeCatalog = {
  off_topic: () => texts().describePublicDataset,
  distress: () => texts().distressMessage,
  unsafe: () =>
    "I can’t process that request. Describe the public dataset you want to find.",
  missing_topic: () =>
    "What kind of dataset are you looking for? For example, river water quality or climate observations.",
  conditions_omitted: ({ labels, explanation }) =>
    `Filters not applied: ${noticeLabels(labels, texts()).join(", ")}.` +
    (explanation === "unsupported" ? " This filter isn’t supported." : ""),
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
  calendar_converted: ({ value, date }) =>
    `Converted “${value}” to the Gregorian date ${date}.`,
  ambiguous_place: ({ value, options }) =>
    `“${value || "This area"}” can mean ${options.join(", ")}. Choose an area from the location menu.`,
  degraded: () =>
    "Search is busy. I searched using your original words without new filters or an AI summary. Use the filter bar to apply filters.",
  plan_unavailable: () =>
    "I searched using your original words without new filters or an AI summary. Use the filter bar to apply filters.",
  file_contents_unavailable: () =>
    "I can’t read or calculate values from the files. Open the dataset to view the original files.",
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
const en = (site: string): Messages => ({
  siteName: site,
  notices,
  catalogSources: "Catalog sources",
  csvExcerptLabel: "CSV field preview",
  columnNames: "Column names: ",
  noLicence: "No licence listed",
  ownLicence: (text) => `Licence: ${text}`,
  fileCount: (count) =>
    `${String(count)}\u00a0${count === 1 ? "file" : "files"}`,
  resultFiles: "Dataset files",
  datasetInfo: "Dataset information",
  aboutResults: "About these results",
  generalOrdering: "These results use the default search order.",
  newFiltersPending: "New filters haven’t been applied.",
  noNewFilters: "No new filters were applied.",
  csvExcerpt: "CSV field preview",
  fileExcerpt: "File excerpt",
  overviewLoading: "Summarizing relevant datasets…",
  overviewNote: "Written by AI. See the sources for details.",
  overviewExpand: "Show full summary",
  overviewCollapse: "Show less",
  overviewRetry: "Try again",
  weakerLabel: "Possible match",
  possibleMatches: "Possible matches",
  missingFileLinks: "The catalog has no links for these files",
  unnamedFile: "Unnamed file",
  download: "Download",
  copyLink: "Copy link",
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
    "Location exclusions aren’t supported. Results may include these places.",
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
  descriptionAction: (open: boolean, title: string) =>
    `${open ? "Show less" : "Show full description"}: ${title}`,
  filenameYears: (value: string) => `Years in file names: ${value}`,
  inferredLanguage: (label: string) => `Inferred language: ${label}`,
  showPossibleMatches: (count: number) =>
    `Show ${count} more possible ${count === 1 ? "match" : "matches"}`,
  conditionsNotConfirmed: "Conditions not confirmed",
  noLocationInformation: "No location information",
  weakerReason: "These datasets are a looser match for your search.",
  exportUnavailable: "These results aren’t available for download.",
  exportTooLarge: "These results are too large to download.",
  exportFailed: "The download failed. Try again in a moment.",
  downloadFormat: (format: string) => `Download results as ${format}`,
  duplicates: (count: number) =>
    `${count} duplicate ${count === 1 ? "dataset" : "datasets"}`,
  keywordSearchNotice: "Used keyword search. Some results may be missing.",
  resultDuration: (seconds: number) => `${seconds.toFixed(1)} sec`,
  mapResultCounts: (box: boolean, visible: number, unknown: number) =>
    `${visible} in the ${box ? "drawn area" : "selected city or county"} · ${unknown} with unknown locations`,
  loadMoreResults: "Load more results",
  endOfList: "That’s the end of the list.",
  noConfirmedConditions: "No results could be confirmed against the filters",
  unconfirmedConditions: "These results may match your filters",
  insufficientVisibleEvidence:
    "The results don’t have enough information to confirm a match.",
  openFileSource: "View source file",
  overviewReady: "AI summary is ready.",
  viewDataset: "View dataset",
  untitledDataset: "Untitled dataset",
  collapseDescription: "Show less",
  expandDescription: "Show full description",
  coverageTime: (label: string) => `Time coverage: ${label}`,
  coverageArea: (label: string) => `Area coverage: ${label}`,
  cardFormat: (label: string) => `Format: ${label}`,
  areaMore: (label: string, count: number) => `${label} +${count} more`,
  mappedArea: "Mapped area",
  unknownArea: "Location unconfirmed",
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
    place: "location",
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
  timeTitleImprecise: "The title’s year is too broad",
  placeMissing: "No confirmed location is listed",
  someFormatsMissing: "Some file formats are unknown",
  someExtensionsMissing: "Some file extensions are unknown",
  conditionMissing: (name: string) => `No ${name.toLowerCase()} is listed`,
  incompleteMetadata: "Dataset information is incomplete",
  goalCoverage: (label: string) => `covers ${label}`,
  unknownWork: (wanted: string) => `. Match not confirmed: ${wanted}`,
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
  searchPublisher: "Find a publisher",
  selectionLimit: "Selection limit reached.",
  moreFilters: "More filters",
  timeFilter: "Time",
  formatFilter: "Format",
  applyFilters: "Apply",
  relaxHint: "Try fewer filters:",
  editQuery: "Edit search",
  ...choices.en,
  adjustFilters: "Edit search filters",
  appliedFilters: "Applied filters",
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
  filterBudget:
    "These filters exceed the 3,500-byte limit. Remove some selections.",
  anyYear: "Any year",
  resultCountGeneral: (count: number) => (count === 1 ? "result" : "results"),
  resultCountRelevant: (count: number) =>
    count === 1 ? "strong match" : "strong matches",
  resultCountConfirmed: (count: number) =>
    count === 1 ? "confirmed match" : "confirmed matches",
  noFilteredResults: "No results match these filters. Try removing a filter.",
  fileBrowseVerificationUnavailable:
    "The catalog check couldn’t finish. Try again in a moment.",
  noResults: "No results found. Try a different search.",
  identityChanged: "Your access changed. Start a new search.",
  resetUnconfirmed:
    "We couldn’t confirm the new search. Try again. You can still see this conversation for now.",
  traceResetUnconfirmed:
    "We couldn’t confirm that sharing stopped or that the record was deleted. Try again.",
  traceWithdrawalUnconfirmed:
    "We couldn’t confirm that sharing stopped. Try again before searching.",
  turnLimit: `You’ve reached the ${String(limits.searchQuestions)}-question limit. Start a new search.`,
  stoppedSent:
    "Stopped waiting. Your question may have reached the server. Start a new search before sending it again.",
  stoppedUnsent: "Stopped waiting.",
  previousSearchExpired:
    "Your previous search expired. You can send your saved question again.",
  sessionExpired: "This search expired. Start a new search.",
  turnUnavailable: "This search didn’t finish. You can try it again.",
  turnResultMissing:
    "The search finished, but its original results are unavailable. You can ask a follow-up, or send your question again for current results.",
  overviewBusy: "AI summaries are busy.",
  overviewUnavailable: "No AI summary for this search.",
  retryTrackingExhausted:
    "Automatic retries have ended. You can try this search again.",
  verificationRetryLater:
    "Browser verification couldn’t finish. Try again in a moment.",
  searchOutOfSync:
    "This search expired or fell out of sync. Start a new search.",
  searchQuota: `The AI search limit has been reached. Try again later. You can still explore public data on ${site}.`,
  searchCapacity: "Search is at capacity. Try again in a moment.",
  searchesRunning:
    "Your earlier searches are still running. Try again when one of them has finished.",
  rateLimit: "You’re sending searches too quickly. Try again in a moment.",
  searchBusy:
    "Search is busy. Your filters are still in place. Try again in a moment.",
  searchAnywayExpired:
    "This search-anyway option expired. Enter your query again.",
  conditionExpired: "Your filters changed or expired. Start a new search.",
  invalidCondition:
    "These filters couldn’t be applied. Choose the year or file format again.",
  invalidQuery: "We couldn’t read that query. Edit it and try again.",
  sessionStoreUnavailable:
    "We couldn’t verify your search conversation. Start a new search when service returns. You can still see this conversation for now.",
  searchUnavailable:
    "We couldn’t complete your search. Your filters are still in place. Try again later.",
  searchDisconnected:
    "The connection dropped before we could confirm this search. Start a new search to reset your filters.",
  maintenance: "Search is down for maintenance. Try again later.",
  maintenanceUntil: (time: string) =>
    `Search is down for maintenance. It should be back at ${time}.`,
  guestQuota: (hourly: boolean) =>
    hourly
      ? "You’ve reached the search limit for this hour."
      : "You’ve reached the search limit for now.",
  networkQuota: "Your network has reached its shared search limit.",
  siteQuota: "The site has reached its shared search limit.",
  retryLaterSuffix: " Try again later.",
  retryHint: (value?: number) =>
    value === undefined ? "" : ` Try again in about ${retryDuration(value)}.`,
  summarySources: {
    remarks: "From dataset notes:",
    process_step: "From processing steps:",
    resource_description: "From the resource description:",
    archived_extract: "From file contents:",
  },
  traceRetention: (period: string) => `The record is kept for up to ${period}.`,
  traceId: (id: string) => `Record ID: ${id}`,
  traceConsent: "I understand and agree to share a record of this search",
  traceReady: "You’re sharing a record of this search.",
  traceQueued: "This question is waiting to be saved.",
  traceCaptured: "Earlier questions were saved.",
  traceDisabled: "You haven’t shared a record of this search.",
  traceRevoked: "Future questions won’t be recorded.",
  traceSaveFailed:
    "Some records couldn’t be saved. Your search results are unaffected.",
  traceVisitorLimit: `This network has reached the ${String(limits.sharingHours)}-hour test record limit. Your search continues with recording off.`,
  traceNotStarted:
    "Test recording is unavailable. Your search continues with recording off.",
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
  traceSharingSelected: "Sharing selected",
  traceStatus: "Record status",
  helpImprove: "Help improve search",
  traceSummary:
    "If you opt in, the maintainers save your questions in this search and how the site handled them, so they can improve results.",
  traceWarning:
    "Questions are saved as typed. Don’t enter passwords or other secrets.",
  traceClose: "Close",
  traceFullDetails: "See Data and privacy",
  tracePurpose:
    "If you opt in, the maintainers privately save your questions and how the site handled them. They use this to find where search goes wrong or falls short, and to improve the site. You can search without sharing.",
  traceSensitiveData:
    "The site saves your questions as you typed them. It only standardizes character forms, such as full-width letters, and removes extra spaces. Nothing is redacted, including any addresses or credentials you type. Don’t enter passwords or other secrets. The record is labeled with a random ID, but its contents may still identify you.",
  traceDeleteHelp:
    "While the search is active, select Stop sharing and delete this record to stop recording and request deletion.",
  traceDeletionViaPrivacy: "Keep your record ID.",
  traceUnavailable: "Test recording is unavailable.",
  traceDeletionContactMissing:
    "Public test recording is unavailable because no deletion contact is configured.",
  traceDidNotStart: "Test recording did not start.",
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
    " · Natural Earth · National Land Surveying and Mapping Center",
  mapCoordinateLegend: "Enter area coordinates (decimal degrees)",
  mapCoordinates: {
    west: "West longitude",
    south: "South latitude",
    east: "East longitude",
    north: "North latitude",
  },
  applyCoordinates: "Preview coordinates",
  chooseCounty: "Choose a city or county",
  chooseOption: "Select one",
  mapSelected: (area: string) => `Area selected: ${area}.`,
  mapInvalidArea: (max: number) =>
    `Each side must be ${max}° or less. The area can’t cross the antimeridian.`,
  mapCancelDraw: "Cancel drawing",
  mapDraw: "Draw area",
  mapUnavailable:
    "The map couldn’t load. You can still choose a county or enter coordinates.",
  mapDrawHint: "Drag from one corner to the opposite corner on the map.",
  homeLink: "depositar AI home",
  backToSearch: "Back to search",
  pageTopics: "Topics on this page",
  helpChapters: {
    usage: {
      label: "Questions and results",
      topics: [
        {
          heading: "Ask a question",
          text: [
            "Describe the data you need in your own words. Try “Find river water quality data in Taiwan.”",
            `The site only searches public datasets on ${site}. It looks at their descriptions, plus the CSV column names and parts of PDF text that have been indexed. It doesn’t search other websites.`,
          ],
        },
        {
          heading: "Read the results",
          text: [
            "Select a dataset title to open its source page. If there’s an AI summary, select a number in it to jump to that dataset below.",
          ],
        },
        {
          heading: "Narrow the results",
          text: [
            "Ask a follow-up, such as “Only show 2022.” You can also use the bar above the results to filter by time, area, format, publisher, data type, language or licence.",
          ],
        },
        {
          heading: "Ask what’s inside a dataset",
          text: [
            "You can ask, for example, “Does number 2 record water temperature, and how was it measured?” The answer quotes the dataset’s files. The site has only read the beginning of some PDFs and the column names of some CSV files.",
          ],
        },
        {
          heading: "Download the list",
          text: [
            "Select Download to save the full list as CSV or JSON. Collapsed results are included.",
          ],
        },
        {
          heading: "Send a search to somebody",
          text: [
            "Select Copy link below your first question, and send the link. Whoever opens it finds the question in the search box and only has to send it. Follow-ups and filters aren’t in the link, and the results can be different later.",
          ],
        },
        {
          heading: "Change the topic",
          text: [
            "Select New search to start over, for example to look for land use after river water quality.",
          ],
        },
      ],
    },
    conditions: {
      label: "Filters and formats",
      topics: [
        {
          heading: "In your question",
          text: [
            "You can name dates, places and formats in your first question. Try “Find Taipei City river water quality monitoring data for 2024, CSV only.”",
          ],
        },
        {
          heading: "Area",
          text: [
            "Search uses the place names you type. After the results appear, you can also open Area to draw a box on the map or choose a city or county, then select Apply.",
          ],
        },
        {
          heading: "Time",
          text: [
            "Dates mean the period the data covers, such as when the water quality was measured.",
            "Lunar dates only work as keywords, such as “the first day of the first lunar month.” Search doesn’t convert them to Gregorian dates for filtering.",
          ],
        },
      ],
    },
    limits: {
      label: "Search limits",
      topics: [
        {
          heading: "What you can’t search for yet",
          text: [
            "The site can’t search for data near a place, filter by distance, or look up and calculate values in a file.",
          ],
        },
        {
          heading: "Time and number of questions",
          text: [
            `The site keeps your search for ${inUnit("en", limits.searchMinutes, "minute")} from your first question. You can ask up to ${String(limits.searchQuestions)} questions in that time.`,
          ],
        },
      ],
    },
    catalog: {
      label: "Full catalog",
      topics: [
        {
          heading: "Use your own AI tool",
          text: [
            `Download the full catalog of public datasets on ${site}, then search, compare and count them with Claude Code or Codex. Just give it the two links below.`,
          ],
        },
        {
          heading: "What’s in the file",
          text: [
            "For each dataset, the catalog has the title, description, publisher and list of files. It also has the column names of some CSV files and the beginning of some PDFs. The data files themselves aren’t included.",
            "The catalog is updated every day. The download is about 17 MB.",
          ],
        },
        {
          heading: "Names and corrections",
          text: [
            "Contact persons, email addresses and the phone numbers we recognize are removed. Names in descriptions and documents stay, because authors are part of the data.",
            "To correct or remove something, contact the publisher of the dataset. The catalog picks up the change with its next update.",
          ],
        },
      ],
    },
  },
  catalogFile: "Download the catalog (SQLite)",
  catalogSkill: "Instructions for AI tools",
  helpClock: (clock: string) => `This search uses ${clock} as today’s date.`,
  privacyTitle: "Data and privacy",
  guestAllowance: (turns: number, seconds: number) =>
    `Guests can search up to ${turns} times every ${duration(seconds)}.`,
  queryLength: (max: number) => `Use ${max} characters or fewer.`,
  turnComplete: (text: string) => `Search complete. ${text}`,
  turnFound: (label: string) => `Found ${label}.`,
  turnConditionsUnapplied: (text: string) =>
    `${text} New filters haven’t been applied.`,
  searchAnyway: (query: string) => `Search for “${query}” anyway`,
  previousResults: (label: string) => `View these results (${label})`,
  fillExample: (label: string) => `${label}: use this example`,
  searchExamples: [
    {
      label: "Northern Taiwan soil temperature (CSV)",
      query: "Find soil temperature in northern Taiwan, 2022, CSV only.",
    },
    {
      label: "Taipei river water quality (CSV)",
      query:
        "Find Taipei City river water quality monitoring data for 2024, CSV only.",
    },
    { label: "Typhoon tracks", query: "Find typhoon track data" },
  ],
  newSearch: "+ New search",
  explorePrefix: "Explore ",
  help: "Help",
  homeSubtitle: `Find research data on ${site}.`,
  moreResultsLoaded: "Loaded more results",
  yourSearch: "Your search",
  stoppedWaiting: "Stopped waiting",
  describePublicDataset: "Tell us what public dataset you’re looking for.",
  enterTopic: "Enter a dataset topic",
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
  turnNewReply: "A new reply is available.",
  turnQuotes: (count: number) =>
    `A new reply quotes ${String(count)} ${count === 1 ? "passage" : "passages"} from the files.`,
  turnResults: "Search results",
  turnClarification: "Refine your search",
  turnReply: "Reply",
  followUpPlaceholder: "Ask a follow-up…",
  searchPlaceholder: "What are you looking for?",
  composerRegion: "Dataset search",
  composerInput: "Search or ask a follow-up",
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
  noticeDegraded: "Reduced service",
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
  retryLater: (delay) =>
    `Choose “${retrySearch}” in about ${secondFormat.format(delay)}.`,
  retryNow: `You can now choose “${retrySearch}”.`,
  feedbackRetry: "We couldn’t send your feedback. Please try again.",
  feedbackHelpful: "Yes",
  feedbackNotHelpful: "No",
  feedbackQuestion: "Were these results helpful?",
  feedbackThanks: "Thank you for your feedback",
  feedbackReported: "Reported",
  feedbackIrrelevant: "Mark not relevant",
  mapBox: "Map selection",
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
