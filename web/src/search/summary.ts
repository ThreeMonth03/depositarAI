import type { Card, TurnResult } from "../api/endpoints";
import { catalogFields } from "../api/endpoints";
import type { ConditionEdit } from "../api/turn";
import { getMessages } from "../locale";
import { isAreaPreference, isMapArea } from "../map-area";
import { DEFAULT_RESULT_LIMIT, type NewAttempt } from "./attempt";
import type { SearchMessage } from "./messages";

type Search = NonNullable<TurnResult["search"]>;

function keywordOnly(search: Search) {
  return search.warnings.includes("vector_recall_unavailable");
}

function checkFailed(search: Search) {
  return (
    search.warnings.includes("file_browse_verification_unavailable") ||
    (search.cards.length === 0 && keywordOnly(search))
  );
}

/** Only public catalog identity goes into the draft, never search text. */
export function missingDatasetLink(search: Search, email?: string) {
  if (checkFailed(search)) return undefined;
  if (search.warnings.includes("condition_filter_unavailable"))
    return undefined;
  if (search.cards.length && search.relevant_count !== 0) return undefined;
  if (!email || !/^[\w.+-]+@[\w.-]+$/.test(email)) return undefined;
  const version = search.data_version;
  if (!version || !/^data-[0-9a-f]{24}$/.test(version)) return undefined;
  const m = getMessages();
  const subject = encodeURIComponent(m.missingDatasetSubject);
  const body = encodeURIComponent(m.catalogVersion(version));
  return `mailto:${email}?subject=${subject}&body=${body}`;
}

function filtersByArea(search: Search) {
  const place = search.applied_conditions?.place;
  return !!place && !isAreaPreference(place);
}

// Whether this search applied any committed condition.
function conditionsApplied(search: Search, areaFilter: boolean): boolean {
  const applied = search.applied_conditions;
  return Boolean(
    areaFilter ||
    applied?.time ||
    applied?.formats ||
    applied?.extensions ||
    catalogFields.some((field) => applied?.[field]),
  );
}

function resultLabel(
  shown: number[],
  relevant: number | null,
  conditioned: boolean,
) {
  const m = getMessages();
  if (relevant === null && conditioned)
    return m.resultCountConfirmed(shown.length);
  if (relevant !== null && shown.every((index) => index < relevant))
    return m.resultCountRelevant(shown.length);
  return m.resultCountGeneral(shown.length);
}

export function resultSections(search: Search, comparisonVisibleCount = 0) {
  const { cards, relevant_count: relevant } = search;
  const mapArea = isMapArea(search.applied_conditions?.place);
  const areaFilter = filtersByArea(search);
  const conditioned = conditionsApplied(search, areaFilter);
  const visibleCount = Math.max(
    relevant ?? cards.length,
    comparisonVisibleCount,
  );
  const primary: number[] = [];
  const weaker: number[] = [];
  const pending: number[] = [];
  const noLocation: number[] = [];
  for (const [index, card] of cards.entries()) {
    if (index >= visibleCount) weaker.push(index);
    else if (areaFilter && card.condition_parts.place === "unknown")
      noLocation.push(index);
    else if (conditioned && card.condition_status !== "match")
      pending.push(index);
    else primary.push(index);
  }
  const duplicates = groupDuplicates(cards, [
    ...primary,
    ...pending,
    ...noLocation,
    ...weaker,
  ]);
  const representatives = (indexes: number[]) =>
    indexes.filter((index) => duplicates.has(index));
  const shown = representatives(primary);
  // The map counts groups whose members all have an unknown place, including
  // those below the relevance cut.
  const unknownLocationCount = mapArea
    ? [...duplicates].filter(([index, members]) =>
        [index, ...members].every(
          (member) => cards[member].condition_parts.place === "unknown",
        ),
      ).length
    : 0;
  const locationCount = mapArea ? duplicates.size - unknownLocationCount : 0;
  const label = resultLabel(shown, relevant, conditioned);
  return {
    conditioned,
    keywordOnly: keywordOnly(search),
    checkFailed: cards.length === 0 && checkFailed(search),
    emptyMessage: emptyMessage(search, conditioned),
    primary: shown,
    weaker: representatives(weaker),
    pending: representatives(pending),
    noLocation: representatives(noLocation),
    moreCount: duplicates.size - shown.length,
    duplicates,
    label,
    countLabel: `${shown.length} ${label}`,
    mapArea,
    locationCount,
    unknownLocationCount,
    relevant,
  };
}

export type ResultSections = ReturnType<typeof resultSections>;

export function mapCounts(search: Search, sections: ResultSections) {
  if (!sections.mapArea) return "";
  return getMessages().mapResultCounts(
    Boolean(search.applied_conditions?.place?.startsWith("bbox:")),
    sections.locationCount,
    sections.unknownLocationCount,
  );
}

export type ResultView = {
  result: TurnResult & { search: Search };
  sections: ResultSections;
  current: boolean;
  replaced: boolean;
  summaryLink?: { href: string; ranks: Set<number> };
  showNote: boolean;
  announce: boolean;
  canRetry: boolean;
  showMore: boolean;
  isSettled: boolean;
  canChoosePlace: boolean;
};

function canLoadMore(source: SearchMessage, search: Search) {
  return (
    source.requestedTopK === DEFAULT_RESULT_LIMIT &&
    search.cards.length === DEFAULT_RESULT_LIMIT &&
    (search.more_relevant ??
      (search.relevant_count === null ||
        search.relevant_count >= search.cards.length))
  );
}

function canRequestSummary(overview: SearchMessage["overview"]) {
  return (
    overview?.state === "offered" ||
    (overview?.state === "failed" && overview.retry)
  );
}

export function overviewAnchor(id: string) {
  return `overview-${id}`;
}

function summaryLink({ overview, id }: SearchMessage) {
  if (overview?.state !== "ready" || !overview.sentences.length)
    return undefined;
  return {
    href: "#" + overviewAnchor(id),
    ranks: new Set(overview.sentences.flatMap(({ sources }) => sources)),
  };
}

function announceSummary(message: SearchMessage, announcing?: SearchMessage) {
  return (
    message === announcing ||
    (message.superseded !== undefined &&
      message.overview !== message.superseded.overview)
  );
}

function resultView(
  message: SearchMessage,
  result: ResultView["result"],
  current: boolean,
  replaced: boolean,
  visible: boolean,
  noted: boolean,
  announcing: SearchMessage | undefined,
  conditionTurn: SearchMessage | undefined,
): ResultView {
  const { search, status } = result;
  const { overview } = message;
  const link = visible ? summaryLink(message) : undefined;
  const canChoosePlace = message === conditionTurn;
  return {
    result,
    sections: resultSections(search, result.comparison_visible_count),
    current,
    replaced,
    summaryLink: link,
    showNote: !noted && visible && overview?.state === "ready",
    announce: current && announceSummary(message, announcing),
    canRetry: current && canRequestSummary(overview),
    showMore: canChoosePlace && status === "ok" && canLoadMore(message, search),
    isSettled: message === announcing && status === "ok",
    canChoosePlace,
  };
}

export function selectTurns(
  messages: SearchMessage[],
  openResults: ReadonlySet<string> = new Set(),
) {
  const results = new Map<string, ResultView>();
  const latest = messages.at(-1);
  const announcing = latest?.superseded ? undefined : latest;
  const newestFirst = [...messages].reverse();
  const latestResult = newestFirst.find((item) => item.result?.search);
  const conditionTurn = newestFirst.find((item) => item.role === "assistant");
  let replaced = false;
  let noted = false;
  for (const message of newestFirst) {
    const { id, result } = message;
    if (!result?.search) continue;
    const current = message === latestResult;
    const view = resultView(
      message,
      { ...result, search: result.search },
      current,
      replaced,
      !replaced && (current || openResults.has(id)),
      noted,
      announcing,
      conditionTurn,
    );
    results.set(id, view);
    if (view.showNote) noted = true;
    // Load more replaces the preceding list, even if it was open.
    replaced = Boolean(message.expandedResults);
  }
  return { messages, latest, announcing, latestResult, conditionTurn, results };
}

function emptyMessage(search: Search, conditioned: boolean): string {
  if (search.cards.length === 0) {
    const m = getMessages();
    if (keywordOnly(search)) return m.noKeywordResults;
    if (checkFailed(search)) return m.fileBrowseVerificationUnavailable;
    if (
      !conditioned &&
      search.warnings.includes("condition_filter_unavailable")
    )
      return m.onlyFilterUnavailable;
    return conditioned ? m.noFilteredResults : m.noResults;
  }
  return "";
}

/** A filter button supplies a label, not a question. A reloaded search
 * has only its saved state, so the caller can fall back to its topic.
 */
export function questionForSearch(
  messages: SearchMessage[],
  { text, edit }: Pick<NewAttempt, "text" | "edit">,
) {
  if (!edit) return text;
  if (edit.op === "restore")
    return messages.find((item) => item.searchVersion === edit.version)
      ?.question;
  return previousSearch(messages)?.question;
}

/** Preserve the source indexes used by citations and result feedback. */
function groupDuplicates(
  cards: readonly Pick<Card, "presentation">[],
  order: readonly number[],
) {
  const byKey = new Map<string, number[]>();
  const groups = new Map<number, number[]>();
  order.forEach((index) => {
    const { presentation } = cards[index];
    const key = presentation?.duplicate_key;
    const previous = key && byKey.get(key);
    if (previous) {
      previous.push(index);
    } else {
      const duplicates: number[] = [];
      groups.set(index, duplicates);
      if (key) byKey.set(key, duplicates);
    }
  });
  return groups;
}

function previousSearch<T extends { result?: TurnResult }>(messages: T[]) {
  return messages.filter((message) => message.result?.search).at(-1);
}

export function expandedResults(
  messages: { result?: TurnResult }[],
  result: TurnResult,
) {
  const last = previousSearch(messages);
  const prior = new Set(last?.result?.search?.cards.map((c) => c.dataset_id));
  return result.search?.cards.some((c) => !prior.has(c.dataset_id))
    ? "added"
    : "updated";
}

/** Keep the line about the last message when "load more" repeats its search. */
export function withShownChanges(
  result: TurnResult,
  messages: { result?: TurnResult }[],
  edit?: ConditionEdit,
): TurnResult {
  if (edit?.op !== "repeat") return result;
  return { changes: previousSearch(messages)?.result?.changes, ...result };
}
