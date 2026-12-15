import type { Messages } from "./locale-zh-tw";

const seconds = new Intl.NumberFormat("en", {
  style: "unit",
  unit: "second",
  unitDisplay: "long",
});

function duration(value: number) {
  const divisor = value % 3600 === 0 ? 3600 : value % 60 === 0 ? 60 : 1;
  const unit = divisor === 3600 ? "hour" : divisor === 60 ? "minute" : "second";
  return new Intl.NumberFormat("en", {
    style: "unit",
    unit,
    unitDisplay: "long",
  }).format(value / divisor);
}

function retryDuration(value: number) {
  const divisor = value < 60 ? 1 : value < 3600 ? 60 : 3600;
  const unit = divisor === 3600 ? "hour" : divisor === 60 ? "minute" : "second";
  return new Intl.NumberFormat("en", {
    style: "unit",
    unit,
    unitDisplay: "long",
  }).format(Math.ceil(value / divisor));
}

const en: Messages = {
  catalogSources: "Catalog sources",
  csvExcerptLabel: "CSV field preview",
  matchedResources: "Matching resources",
  resourceExcerpts: "File previews",
  datasetInfo: "Dataset information",
  aboutResults: "About these results",
  generalOrdering: "These results use the default search order.",
  newFiltersPending: "New filters haven’t been applied.",
  noNewFilters: "No new filters were applied.",
  csvExcerpt: "CSV field preview",
  fileExcerpt: "File excerpt: ",
  overviewLoading: "Summarizing relevant datasets…",
  overviewNote:
    "AI summarizes the dataset descriptions. See the sources for details.",
  overviewRetry: "Try again",
  weakerLabel: "Less relevant",
  missingFileLinks: "The catalog has no links for these files",
  download: "Download",
  conditionsUnknown: "We couldn’t confirm which filters were applied",
  lunarDate: "lunar date",
  omittedNames: {
    中文: "Chinese",
    英文: "English",
    語言: "language",
    地點排除: "excluded locations",
    偏好: "preferences",
    時間: "time",
    新時間: "new time filter",
  },
  locationExcluded: (label: string) => `exclude ${label}`,
  exclusionUnsupported:
    "Location exclusions aren’t supported. Results may include these places.",
  filtersOmitted: (label: string) => `Not applied: ${label}`,
  dismissOmission: (label: string) => `Dismiss notice: ${label}`,
  nextSearchKeeps: (label: string) => `Kept for your next search: ${label}`,
  appliedAreaNotice: (label: string) => `Applied area: ${label}.`,
  keptConditions: (label: string) => `Still applied: ${label}`,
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
  degradedConditions: "General search with no filters applied",
  noConfirmedConditions: "No results could be confirmed against the filters",
  unconfirmedConditions: "These results may match your filters",
  insufficientVisibleEvidence:
    "The results don’t have enough information to confirm a match.",
  openFileSource: "View source file",
  overviewReady: "AI summary is ready.",
  overviewCoverageNote:
    " Years mentioned in descriptions may be missing from the coverage dates.",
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
  coverageNoStart: "Start date unavailable",
  coverageNoEnd: "End date unavailable",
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
  catalogNames: {
    publisher: "Publisher",
    data_type: "Data type",
    language: "Language",
  },
  languageLabels: {
    zho: "Chinese",
    eng: "English",
    tgl: "Tagalog",
    cmn: "Mandarin",
    nan: "Southern Min",
    nut: "Nung",
    lha: "Laha",
  },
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
    count === 1 ? "highly relevant result" : "highly relevant results",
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
  turnLimit: "You’ve reached the 20-question limit. Start a new search.",
  stoppedSent:
    "Stopped waiting. Your question may have reached the server. Start a new search before sending it again.",
  stoppedUnsent: "Stopped waiting.",
  previousSearchExpired:
    "Your previous search expired. You can send your saved question again.",
  sessionExpired: "This search expired. Start a new search.",
  turnUnavailable:
    "We couldn’t complete your search. Your question wasn’t submitted. Try again.",
  turnResultMissing:
    "The search finished, but its original results are unavailable. You can ask a follow-up or submit a new question for current results.",
  overviewBusy: "AI summaries are busy.",
  overviewUnavailable: "An AI summary isn’t available for this search.",
  retryTrackingExhausted:
    "Automatic retries have ended. You can try this search again.",
  verificationRetryLater:
    "Browser verification couldn’t finish. Try again in a moment.",
  searchOutOfSync:
    "This search expired or fell out of sync. Start a new search.",
  searchQuota:
    "The AI search limit has been reached. Try again later. You can still explore public data on depositar.",
  searchCapacity: "Search is at capacity. Try again in a moment.",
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
  traceContents:
    "The record includes filters before and after the search, requests for clarification, datasets and their order, warnings, and processing time.",
  traceId: (id: string) => `Record ID: ${id}`,
  traceDetailedSteps:
    "The record also includes datasets and scores considered at each step, plus overview citations and validation metadata, including which citations were kept.",
  traceRanking:
    "It also includes the search text used to rank the results, including translations, and the versions used to reproduce that ranking.",
  traceConsent: "I understand and agree to share a record of this search",
  traceReady: "You’re sharing a record of this search.",
  traceQueued: "This question is waiting to be saved.",
  traceCaptured: "Earlier questions were saved.",
  traceDisabled: "You haven’t shared a record of this search.",
  traceRevoked: "Future questions won’t be recorded.",
  traceSaveFailed:
    "Some records couldn’t be saved. Your search results are unaffected.",
  traceVisitorLimit:
    "This network has reached the 24-hour test record limit. Your search continues with recording off.",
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
  traceStatus: "Record status",
  helpImprove: "Help improve search",
  tracePurpose:
    "If you opt in, the maintainers privately save your questions and how the site processed them to find problems and improve search. You can search without sharing.",
  traceSensitiveData:
    "The site normalizes Unicode and whitespace in your questions and saves them without redaction, including any addresses or credentials you type. Do not enter passwords or other secrets. A random ID labels the record, and the contents may still identify you.",
  traceDeleteHelp:
    "While the search is active, select Stop sharing and delete this record to stop recording and request deletion.",
  traceDeletionViaPrivacy:
    "Keep the record ID. For deletion after expiry or a reload, see the contact on the Privacy and data page.",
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
  helpTitle: "Help | depositar AI",
  backToSearch: "Back to search",
  helpChaptersLabel: "Help topics",
  helpChapters: {
    usage: "How to search",
    conditions: "Filters and formats",
    limits: "Search limits",
    privacy: "Data and privacy",
    "test-records": "Help improve search",
  },
  helpQuery:
    "Ask a question in your own words. Try “Find river water quality data in Taiwan.”",
  helpCitations:
    "Results list datasets from depositar. If there’s an AI summary, select a citation number to jump to its dataset.",
  helpRefine:
    "Narrow your search with a follow-up like “Only show 2022.” You can also filter by time, area, format, publisher, data type, or language above the results.",
  helpDownload:
    "Select a dataset title to open its source page. Download saves the full result list as CSV or JSON, including collapsed results.",
  helpDates:
    "Include dates, places, and formats in your first question. Try “Find Taipei City river water quality monitoring data for 2024, CSV only..” After the results appear, open Area to select a city or draw a box on the map, then select Apply.",
  helpScope:
    "Dates refer to the period the data covers, such as when water quality was measured. Search uses the place names you enter. Nearby searches, distance filters, and questions about file contents are unavailable.",
  helpLunar:
    "You can search for a lunar date as text, such as “the first day of the first lunar month.” Search doesn’t convert lunar dates to Gregorian dates for filtering.",
  helpClock: (clock: string) => `This search uses ${clock} as today’s date.`,
  helpNewSearch:
    "Select New search to change topics. For example, you can start a search for land use after looking up river water quality.",
  helpSession:
    "You can ask up to 20 questions within 30 minutes of your first question.",
  helpIndexedData:
    "Search covers public dataset descriptions on depositar, indexed CSV fields, and some indexed PDF text.",
  helpPrivacyDetails:
    "See Privacy and data for the search, feedback, and connection records the site keeps, how long it keeps them, and who can access them.",
  privacyTitle: "Privacy and data",
  privacyBackToHelp: "Back to help",
  helpOptIn:
    "If you see Help improve search, you can choose to share a separate test record before you start. It can help maintainers see why a search went wrong. Sharing is optional.",
  helpWithdraw:
    "The panel explains what’s in the record and how long it’s kept. While the search is active, select Stop sharing and delete this record. If the search has expired or you reloaded the page, give the record ID to the maintainers and ask them to delete it.",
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
      label: "Northern Taiwan soil samples (CSV)",
      query: "Find northern Taiwan soil samples for 2024, CSV only.",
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
  homeSubtitle: "Find research data on depositar.",
  moreResultsLoaded: "Loaded more results",
  yourSearch: "Your search",
  stoppedWaiting: "Stopped waiting",
  describePublicDataset: "Tell us what public dataset you’re looking for.",
  enterTopic: "Enter a dataset topic",
  restartKeepQuestion: "Start a new search and keep your question",
  retrySearch: "Try this search again",
  areaFilter: "Area",
  mapLoading: "Loading map…",
  selectMapAreaClear: "Clear area",
  turnNewReply: "A new reply is available.",
  turnResults: "Search results",
  turnClarification: "Refine your search",
  turnReply: "Reply",
  followUpPlaceholder: "Ask a follow-up…",
  searchPlaceholder: "What are you looking for?",
  composerRegion: "Dataset search",
  composerInput: "Search or ask a follow-up",
  composerSubmit: "Search",
  exploreNewTab: "Explore depositar (opens in a new tab)",
  conversationRegion: "Search conversation",
  searchExamplesRegion: "Search examples",
  languageTarget: "Chinese",
  languageSwitch: "Switch to Chinese",
  languageLoadFailed: "Couldn’t load Chinese. Try again.",
  siteDescription:
    "Explore depositar datasets by asking a question and following up.",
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
    `We’ll retry in about ${seconds.format(delay)} (attempt ${retry} of ${attempts}).`,
  progressReconnect: "Connection lost. Reconnecting…",
  progressBusy: "Search is busy",
  progressSearching: "Searching…",
  progressElapsed: (seconds) => `Elapsed time: ${seconds} s`,
  progressStop: "Stop waiting",
  retryLater: (delay) =>
    `Choose “Retry this search” in about ${seconds.format(delay)}.`,
  retryNow: "You can now choose “Retry this search”.",
  feedbackRetry: "We couldn’t send your feedback. Please try again.",
  feedbackHelpful: "Helpful",
  feedbackNotHelpful: "Not helpful",
  feedbackGroup: "Answer feedback",
  feedbackQuestion: "Were these results helpful?",
  feedbackThanks: "Thank you for your feedback",
  feedbackReportIrrelevant: "Mark as not relevant",
  feedbackReported: "Reported",
  feedbackIrrelevant: "Not relevant",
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
  mapNearby: (name) => `${name} and nearby areas`,
  regionNorth: "Northern Taiwan",
  regionCentral: "Central Taiwan",
  regionSouth: "Southern Taiwan",
  regionEast: "Eastern Taiwan",
  regionIslands: "Outlying islands",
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
};

export default en;
