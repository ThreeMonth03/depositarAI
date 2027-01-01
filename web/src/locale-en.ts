import { inUnit } from "./duration";
import choices from "./generated/choices";
import limits from "./generated/limits";
import * as help from "./help/en";
import type { HelpFacts } from "./help/facts";
import { helpPage } from "./help/facts";
import { datasets } from "./locale-en/datasets";
import { filters } from "./locale-en/filters";
import { map } from "./locale-en/map";
import { seePage, siteAnswers } from "./locale-en/site-answers";
import type { Messages } from "./locale-zh-tw";
import { areaLabel } from "./map-area";
import type { Facts } from "./privacy/facts";
import type { NoticeCatalog } from "./search/notices";
import {
  excludedNames,
  noticeLabels,
  removedLimits,
  unquotedLabels,
  unsetChoices,
} from "./search/notices";

const restoreSearch = "Go back to this search";
const undoChange = "Undo";
const searchNumber = (version: number) => ` (number ${String(version)})`;

function duration(value: number) {
  const divisor = value < 60 ? 1 : value < 3600 ? 60 : 3600;
  const unit = divisor === 3600 ? "hour" : divisor === 60 ? "minute" : "second";
  return inUnit("en", Math.ceil(value / divisor), unit);
}

function noticePeriod(value: string) {
  const [start, end = start] = value.split(" ");
  return start === end ? start : `${start}–${end}`;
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
    if (explanation === "unsupported")
      return `This site can’t filter by “${unquotedLabels(labels, texts()).join("”, “")}”.`;
    return `Filters not applied: ${noticeLabels(labels, texts()).join(", ")}.`;
  },
  place_exclusion_unapplied: ({ labels }) =>
    texts().placesKept(excludedNames(labels, texts()).join(", ")),
  searched_as_text: ({ labels }) => {
    const names = noticeLabels(labels, texts()).map((name) => `“${name}”`);
    return names.length > 1
      ? `${names.join(", ")} were searched as text, not used as filters. To filter, use the filters above the results.`
      : `${names[0]} was searched as text, not used as a filter. To filter, use the filters above the results.`;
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
    "Search is busy. This time, we searched for your message as you typed it. No filters from it were applied, and there is no AI summary. To filter, use the filters above the results.",
  plan_unavailable: () =>
    "This time, we searched for your message as you typed it. No filters from it were applied, and there is no AI summary. To filter, use the filters above the results.",
  file_contents_unavailable: () =>
    "This site can read only the beginning of some files, and it can’t calculate values. Open a dataset to see its files.",
  preference_unapplied: () =>
    "Preferences weren’t applied as filters. Check them on the dataset page.",
  no_preferred_area_match: () =>
    "None of these results is known to cover the place that you named.",
  recency_order: () =>
    "Among equally relevant datasets, newer data comes first. Without a data date, the last update counts.",
  search_unchanged: () =>
    "Your search stayed the same. To change topics, select “New search”.",
  value_not_answered: () =>
    "Relevant datasets may contain the values you need. Open a dataset to check its original values.",
  lunar_time_unapplied: () =>
    "The lunar date filter wasn’t applied. Enter a Gregorian date or range.",
  direct_value_unavailable: () =>
    "This site can’t answer or compare values directly.",
  version_excluded: () =>
    "The version that you named is left out where the catalog identifies it.",
  version_unconfirmed: () =>
    "The catalog doesn’t show which file is the version you asked for. Open the dataset to check its files.",
  version_unlinked: ({ value, date }) =>
    `File version ${date}: ${value}. The catalog has no link to this file.`,
};
const en = (site: string, siteTitle: string): Messages => ({
  siteName: site,
  siteTitle,
  ...datasets,
  ...filters,
  ...map,
  notices,
  catalogSources: "Catalog sources",
  aboutResults: "About these results",
  generalOrdering:
    "The order is less precise this time, so a better match may be further down.",
  goToOverview: "Go to AI summary",
  backToOverview: "Back to AI summary",
  overviewLoading: "Summarizing relevant datasets…",
  overviewWarning: "Can be wrong. Check the original data.",
  overviewNote: "Written by AI. It may be wrong. Check the sources.",
  overviewExpand: "Show full summary",
  overviewCollapse: "Show less",
  overviewRequest: "Generate AI summary",
  whereToLook: "Files that may have the answer",
  overviewRetry: "Try again",
  overviewRetryNow: "You can try the AI summary again now.",
  overviewRetrying: "Writing the AI summary again.",
  weakerLabel: "Possible match",
  possibleMatches: "May be related",
  cite: "Download citation",
  citationFailed: "Couldn’t download the citation. Try again.",
  downloadShare: "Download and share",
  downloadList: (format: string) => `Download list (${format})`,
  downloadCitations: "Download citations (RIS)",
  exportUnavailable: "These results aren’t available for download.",
  exportTooLarge:
    "This list is too large to download. Add a filter to make it shorter.",
  exportFailed: "The download failed. Try again in a moment.",
  keepSearch: `Keep for ${String(limits.searchMinutes)} more minutes`,
  extensionGranted: `Your search has ${String(limits.searchMinutes)} more minutes.`,
  extensionFull: (canDownload) =>
    `The site is too busy to keep your search longer. Please try again in a moment${canDownload ? ", or download the list" : ""}.`,
  extensionFailed: "We couldn’t confirm the extra time. Please try again.",
  extensionLimit: "You can’t extend this search again.",
  downloadBeforeExpiry: "You can still download the list.",
  resultsExpiring:
    `This search expires within ${inUnit(
      "en",
      limits.searchWarningSeconds / 60,
      "minute",
    )}. ` + "Its results and filters will then disappear.",
  copyLink: "Copy link to this search",
  copyQuestion: "Copy question",
  copyQuestionByHand:
    "Copying didn’t work. Please select your question and copy it yourself.",
  openSourceCatalog: "Go to the original catalog",
  copySummary: "Copy summary and sources",
  copySummaryByHand:
    "Copying didn’t work. Please select the summary and copy it yourself.",
  linkOmissions: (names) =>
    `This question doesn’t mention these filters: ${names}.`,
  linkTooLong: "This search is too long for a link.",
  linkEmpty: "This search can’t be put into a link.",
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
  linkCopied: (question, leftOut) =>
    `Copied a link to “${question}”` +
    (leftOut.length ? `, without ${leftOut.join(", ")}.` : "."),
  summaryCopied: "Copied the summary and its sources.",
  copyLinkByHand: "Copying didn’t work. Please copy this link yourself:",
  omittedNames: {
    archive_format: "archive files",
    spreadsheet_format: "spreadsheets",
    editable_format: "editable documents",
    place: "place",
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
  placesKept: (names) =>
    `This site can’t exclude places. Results may include ${names}.`,
  overview: "AI summary",
  overviewSource: (rank: number, title: string) => `Source ${rank}: ${title}`,
  showMore: "Show more",
  resultsNotPrinted: (count: number) =>
    count === 1
      ? "1 more result is not printed."
      : `${String(count)} more results are not printed.`,
  keywordSearchNotice:
    "Only the words you typed were compared. Some results may be missing.",
  partFailed: "Part of this search didn’t work.",
  missingDataset: "Email us about a missing dataset",
  missingDatasetSubject: "A dataset that the search doesn’t find",
  catalogVersion: (version: string) => `Catalog version: ${version}`,
  searchReference: (code: string) =>
    `Please add what you were looking for. This reference can help us find the search while we keep our records: ${code}`,
  loadMoreResults: "Show more results",
  periods: "Timeline",
  periodsMissing: (count) => `${String(count)} without a clear date`,
  insufficientVisibleEvidence:
    "The results don’t have enough information to confirm a match.",
  overviewReady: "AI summary is ready.",
  resultCountGeneral: (count: number) => (count === 1 ? "result" : "results"),
  resultCountRelevant: (count: number) =>
    count === 1 ? "good match" : "good matches",
  resultCountConfirmed: (count: number) =>
    count === 1 ? "dataset matches" : "datasets match",
  noCloseMatch: (count) =>
    `No exact match. ${String(count)} ${count === 1 ? "close match" : "close matches"}`,
  fartherMatch: (count) =>
    count === 1
      ? "This one matches your filters, but is further from your topic."
      : `These ${String(count)} match your filters, but are further from your topic.`,
  closestCount: (count) =>
    `${String(count)} ${count === 1 ? "close match" : "close matches"}`,
  uncertainEmpty: (count?: number) => {
    const candidates = count
      ? `${String(count)} ${count === 1 ? "dataset" : "datasets"}`
      : "Some datasets";
    return `No confirmed matches. ${candidates} may match your filters.`;
  },
  noFilteredResults: "No datasets match these filters.",
  noHelpfulRemoval: "No datasets match these filters. Try other search words.",
  fileBrowseVerificationUnavailable:
    "The catalog check couldn’t finish. Try again in a moment.",
  noResults: "No datasets found. Try other search words.",
  incompleteSearch:
    "Part of the search didn’t work, so there may still be matching datasets. Please try again.",
  noKeywordResults:
    "Only the search for words worked this time, and it found nothing. Please try again in a moment.",
  identityChanged: "Your earlier search is no longer valid.",
  resetUnconfirmed:
    "We couldn’t confirm that the site deleted your previous search.",
  traceResetUnconfirmed:
    "We couldn’t confirm that sharing stopped or that the record was deleted. Withdraw the record again.",
  traceWithdrawalUnconfirmed:
    "We couldn’t confirm that sharing stopped. Try again before searching.",
  turnLimit: `This search has reached its limit of ${String(limits.searchQuestions)} questions.`,
  stoppedSent: "Stopped waiting. Your question may have reached the server.",
  checkReply: "Check for a reply",
  stoppedUnsent: "Stopped waiting.",
  previousSearchExpired:
    "Your previous search expired. You can send your saved question again.",
  previousSearchExpiredEmpty:
    "Your previous search expired. You can type a new question.",
  sessionExpired: "This search has expired.",
  turnUnavailable: "Your search started but didn’t finish.",
  turnNotAdmitted: "The site didn’t get your question. You can send it again.",
  replyUnknown: "We don’t know whether your previous question was answered.",
  turnResultMissing:
    "Your question was answered, but the site no longer has the answer.",
  overviewBusy: "The AI summary service is busy.",
  overviewWaiting: "The service is busy. Waiting…",
  overviewUnavailable: "No summary was written for this search.",
  overviewLost: "The AI summary was lost when you reloaded the page.",
  overviewFailed: "We couldn’t write the AI summary.",
  retryTrackingExhausted:
    "Automatic retries have ended. You can try this search again.",
  verificationRetryLater:
    "Browser verification couldn’t finish. Try again in a moment.",
  entryContractChanged:
    "The site is being updated, or it isn’t set up correctly. Try again in a few minutes.",
  searchOutOfSync: "This search expired, or it changed in another tab.",
  newSearchQuota: `The limit for new searches has been reached. You can still explore public data on ${site}.`,
  searchCapacity:
    "Too many searches are open at the moment. Please try again later.",
  requestRefused:
    "The site couldn’t accept this search. Reload the page and try again.",
  requestTooLarge: "Your question is too long. Shorten it and try again.",
  requestReference: (code: string) => ` (Reference ${code})`,
  searchesRunning:
    "Your earlier searches are still running. Try again when one of them has finished.",
  rateLimit: "Too many searches in a short time.",
  searchBusy: "Search is busy, so this request wasn’t processed.",
  busyCatalog:
    "You can also download the catalog and search it on your computer",
  searchAnywayExpired: "That button has expired. Enter your question again.",
  conditionExpired: "Your filters changed or expired.",
  invalidCondition:
    "This filter couldn’t be applied. Check what you changed, and try again.",
  invalidTimezone:
    "The site doesn’t know the time zone of your browser. Check the time zone of your device, and try again.",
  invalidQuery: "We couldn’t read that query. Edit it and try again.",
  invisibleCharacters:
    "Your question has an invisible character, which can come with pasted text. Type the question and try again.",
  followUpUnavailable:
    "We couldn’t update your search. You still see your earlier results.",
  searchUnavailable: "We couldn’t complete your search. Try again later.",
  unreadableReply: "We couldn’t read the reply.",
  searchDisconnected:
    "The connection dropped before we could confirm this search.",
  maintenance: "Search is unavailable for now. Please try again later.",
  maintenanceUntil: (time: string) =>
    `Search is down for maintenance. It should be back at ${time}.`,
  guestQuota: (hourly: boolean) =>
    hourly
      ? "You’ve reached the search limit for this hour."
      : "You’ve reached the search limit for now.",
  networkQuota: "Your network has reached its shared search limit.",
  siteQuota: "The site has reached its shared search limit.",
  retryHint: (seconds) => ` Try again in about ${duration(seconds)}.`,
  traceRetention: (period: string) =>
    `The record is kept for up to ${period}. Until then, you can ask us to delete it.`,
  traceId: (id: string) => `Record ID: ${id}`,
  traceConsent: "I understand and agree to share a record of this search",
  traceReady: "No question has been saved yet.",
  traceQueued: "This question is waiting to be saved.",
  traceCaptured: "Earlier questions were saved.",
  traceDisabled: "You haven’t shared a record of this search.",
  traceRevoked: "Sharing stopped.",
  traceSaveFailed:
    "Some records couldn’t be saved. Your search results are unaffected.",
  traceVisitorLimit: `Each network can share one search every ${String(limits.sharingHours)} hours, and yours already has. Your search isn’t affected.`,
  traceNotStarted:
    "Sharing is unavailable at the moment. Your search isn’t affected.",
  traceDeletionComplete: "Sharing stopped and the saved record was deleted.",
  traceDeletionPending:
    "Sharing stopped. Deletion is pending. Check again later.",
  traceDeletionPendingContact:
    "Sharing stopped. Deletion is pending. Contact the maintainers to check its status.",
  traceDeletionRetry:
    "Sharing stopped. We couldn’t delete the record yet. Try again.",
  traceDeletionContact:
    "Sharing stopped. We couldn’t confirm deletion. Contact the maintainers.",
  traceNeedsAttention: "View record problem",
  traceSharingOn: "Sharing is on",
  traceSharingSelected: "Sharing is selected",
  traceStatus: "Record status",
  helpImprove: "Help improve search",
  traceSummary: (operator?: string) =>
    `If you opt in, ${operator ?? "the operator of this site"} also saves the original words of your questions in this search and how the site handled them, to improve the results.`,
  traceWarning:
    "Questions are saved as typed. Don’t enter passwords or other secrets.",
  traceFullDetails: "See Data and privacy",
  traceUnavailable: "Sharing is unavailable at the moment.",
  traceDeletionContactMissing:
    "Sharing is unavailable because this site has no contact address yet.",
  traceDidNotStart: "Sharing did not start.",
  traceDeleting: "Processing deletion request…",
  traceRetryWithdrawal: "Try again",
  traceWithdraw: "Stop sharing and delete this record",
  traceCheckDeletion: "Check deletion status",
  headerRegion: "Main",
  footerRegion: "About this site",
  homeLink: `${siteTitle} home`,
  backToSearch: "Back to search",
  pageTopics: "Topics on this page",
  helpPage: (facts: Omit<HelpFacts, "site">) =>
    helpPage(help, { site, ...facts }),
  siteAnswers: (facts: Facts) => siteAnswers(site, facts),
  seePage,
  privacyTitle: "Data and privacy",
  sourceCode: "Source code",
  queryLength: (max: number) => `Use ${max} characters or fewer.`,
  turnComplete: (text: string) => `Search complete. ${text}`,
  turnFound: (label: string) => `Search complete. ${label}.`,
  turnConditionsUnapplied: (text: string) =>
    `${text} New filters haven’t been applied.`,
  searchAnyway: (query: string) => `Search for “${query}” anyway`,
  earlierSearchQuestion: (topic: string) =>
    `This seems to be about your earlier search for “${topic}”. To ask about its datasets, go back to that search first, then ask again. If you mean the current list, add “on this page” to your question.`,
  viewPrevious: "View previous results",
  viewNext: "View next results",
  undoChange,
  undoChangeLabel: (change: string) => `${undoChange} (${change})`,
  openCount: "Show these datasets",
  restoreSearch,
  restoreSearchLabel: (version: number, description: string) =>
    `${restoreSearch}${searchNumber(version)}: ${description}`,
  numberedSearch: (version: number, description: string) =>
    `${description}${searchNumber(version)}`,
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
    "This is the answer from before you reloaded. The page can’t show your question again.",
  earlierSearchUnavailable:
    "This search is no longer kept. Please enter it again.",
  unchangedWithHistory: `Your search stayed the same. To return to an earlier search, select “${restoreSearch}” below it.`,
  previousResults: (label) =>
    label ? `Earlier results (${label})` : "Earlier results",
  fillExample: (label: string) => `${label}: use this example`,
  literal: {
    label: "Search dataset titles and descriptions",
    resumedSearch: "You can return to an earlier search.",
    siteDescription: `Search ${site} datasets.`,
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
  homeSubtitle: "Describe the research data you need in one sentence.",
  resultsUpdated: "Results updated",
  moreResultsLoaded: "Loaded more results",
  yourSearch: "Your search",
  stoppedWaiting: "Stopped waiting",
  editQuestion: "Edit your question",
  edit: "Edit",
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
  retrySearch: "Try this search again",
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
  firstColumnsQuestion: "e.g. Which columns does dataset 1 have?",
  editPreviousQuestion: (text: string) => `Edit previous question: ${text}`,
  editDraft: (text: string) => `Edit draft: ${text}`,
  searchPlaceholder: "What data are you looking for?",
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
  siteDescription: `Find public research datasets on ${site} with one sentence, and ask follow-up questions.`,
  cancel: "Cancel",
  close: "Close",
  accessChecking: "Checking access…",
  accessWillSend: "We’ll send your question when the access check finishes.",
  verificationWillSend: "We’ll send your question after you verify again.",
  accessNotSent: "The question in the box wasn’t sent.",
  accessUnavailable:
    "The search service can’t be reached right now. Please try again later.",
  accessRecheck: "Try again",
  verifying: "Verifying your browser…",
  verificationDraftUnavailable:
    "We couldn’t save your question. Please enter it again after verification.",
  verificationContinue: "Continue to verification",
  verificationConditionsUnchanged: "Your filters stayed the same.",
  verificationInterrupted: "Verify your browser again to start a new search.",
  verificationFailed:
    "We couldn’t verify your browser. Enable cookies and JavaScript, then try again.",
  verificationRetry: "Verify again",
  siteNotice: "Site announcement",
  noticeScheduled: "Scheduled maintenance",
  noticeDegraded: "Some features are off",
  // On a phone, a longer name takes a line from the text beside it.
  noticeMore: "More",
  noticeLess: "Less",
  noticeDismiss: "Close announcement",
  reconnectHint: "Checking the status of your search. Please wait.",
  busyHint: (delay, retry, attempts) =>
    `We’ll retry in about ${inUnit("en", delay, "second")} (attempt ${retry} of ${attempts}).`,
  progressReconnect: "Connection lost. Reconnecting…",
  progressBusy: "Search is busy",
  progressSearching: "Searching…",
  progressElapsed: (seconds) => `Elapsed time: ${seconds} s`,
  progressStop: "Stop waiting",
  progressKeepQuestion: "You can stop waiting and keep your question.",
  retryLater: (delay) =>
    `You can try again in ${
      delay < 120 ? inUnit("en", delay, "second") : `about ${duration(delay)}`
    }.`,
  filterWait: (seconds) =>
    `Filters can’t be changed right now. Try again in about ${duration(seconds)}.`,
  retryNow: "You can try again now.",
  feedbackRetry: "We couldn’t send your feedback. Please try again.",
  feedbackHelpful: "Helpful",
  feedbackNotHelpful: "Not helpful",
  feedbackQuestion: "Was this helpful?",
  feedbackThanks: "Thank you for your feedback",
  feedbackReported: "Reported",
  feedbackIrrelevant: "Not relevant",
});

export default en;
