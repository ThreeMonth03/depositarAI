import type { Card, TurnResult } from "../api/endpoints";
import { catalogFields } from "../api/endpoints";
import { getMessages } from "../locale";
import { areaLabel, isAreaPreference, isMapArea } from "../map-area";
import { hasNoticeCode } from "./notices";

type Search = NonNullable<TurnResult["search"]>;

function keywordOnly(search: Search) {
  return search.warnings.includes("vector_recall_unavailable");
}

/** Whether something broke. A filter that the site doesn't have is no failure. */
function partFailed(search: Search, result?: TurnResult) {
  return (
    search.warnings.includes("file_browse_verification_unavailable") ||
    search.warnings.includes("condition_filter_unavailable") ||
    search.warnings.includes("rerank_fallback") ||
    keywordOnly(search) ||
    (result && result.status !== "ok") ||
    Boolean(result?.search_words?.translation_unavailable)
  );
}

export function incompleteSearch(search: Search, result?: TurnResult) {
  return (
    partFailed(search, result) ||
    Boolean(
      result?.notices?.some(
        (notice) =>
          // Without an exclusion the list could only have been longer.
          (hasNoticeCode(notice, "conditions_omitted") &&
            notice.params.labels.some(({ kind }) => kind !== "excluded")) ||
          hasNoticeCode(notice, "place_exclusion_unapplied"),
      ),
    )
  );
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
  unconfirmed: number,
) {
  const m = getMessages();
  if (conditioned && (relevant === null || (!shown.length && unconfirmed)))
    return m.resultCountConfirmed(shown.length);
  if (relevant !== null && shown.every((index) => index < relevant))
    return m.resultCountRelevant(shown.length);
  return m.resultCountGeneral(shown.length);
}

/** Which part of the list shows each card, by its index. */
function placeCards(
  { cards }: Search,
  visibleCount: number,
  areaFilter: boolean,
  conditioned: boolean,
) {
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
  return { primary, pending, noLocation, weaker };
}

/** The map counts groups whose members all have an unknown place, including
 * those below the relevance cut. */
function countUnknownPlaces(cards: Card[], groups: Map<number, number[]>) {
  return [...groups].filter(([index, members]) =>
    [index, ...members].every(
      (member) => cards[member].condition_parts.place === "unknown",
    ),
  ).length;
}

// A plain search takes the words as written, so other words can help.
function canReword(search: Search, incomplete: boolean, result?: TurnResult) {
  return (
    search.cards.length > 0 || !incomplete || result?.status === "degraded"
  );
}

export function resultSections(
  search: Search,
  comparisonVisibleCount = 0,
  result?: TurnResult,
  hasRemoval = Boolean(search.filter_suggestions?.length),
) {
  const { cards, relevant_count: relevant } = search;
  const mapArea = isMapArea(search.applied_conditions?.place);
  const areaFilter = filtersByArea(search);
  const conditioned = conditionsApplied(search, areaFilter);
  const visibleCount = Math.max(
    relevant ?? cards.length,
    comparisonVisibleCount,
  );
  const parts = placeCards(search, visibleCount, areaFilter, conditioned);
  const duplicates = groupDuplicates(cards, Object.values(parts).flat());
  const representatives = (indexes: number[]) =>
    indexes.filter((index) => duplicates.has(index));
  const shown = representatives(parts.primary);
  const pending = representatives(parts.pending);
  const noLocation = representatives(parts.noLocation);
  const weaker = representatives(parts.weaker);
  const overlap = conditioned
    ? weaker.filter((index) => cards[index].condition_status !== "match").length
    : 0;
  const unconfirmed = pending.length + noLocation.length + overlap;
  const unknownLocationCount = mapArea
    ? countUnknownPlaces(cards, duplicates)
    : 0;
  const incomplete = incompleteSearch(search, result);
  return {
    conditioned,
    keywordOnly: keywordOnly(search),
    incomplete,
    partFailed: partFailed(search, result),
    checkFailed: cards.length === 0 && incomplete,
    canReword: canReword(search, incomplete, result),
    ...emptyState(search, conditioned, incomplete, hasRemoval, result),
    primary: shown,
    weaker,
    pending,
    noLocation,
    duplicates,
    ...resultCounts(
      shown,
      relevant,
      conditioned,
      unconfirmed,
      weaker.length,
      overlap,
      Boolean(search.more_relevant),
    ),
    mapArea,
    locationCount: mapArea ? duplicates.size - unknownLocationCount : 0,
    unknownLocationCount,
    relevant,
  };
}

function resultCounts(
  shown: number[],
  relevant: number | null,
  conditioned: boolean,
  unconfirmed: number,
  weaker: number,
  overlap: number,
  hasMore: boolean,
) {
  const m = getMessages();
  const suffix = resultLabel(shown, relevant, conditioned, unconfirmed);
  const moreCount = unconfirmed + weaker - overlap;
  const counted = `${String(shown.length)} ${suffix}`;
  const counts = {
    moreCount,
    nothingClose: false,
    farLabel: "",
    firstLabel: "",
    suffix,
    moreLabel: m.showMore(moreCount, unconfirmed),
    weakerTitle: m.possibleMatches,
    shortCount: counted,
    countLabel: moreCount
      ? `${counted}${m.andMoreResults(weaker, unconfirmed, overlap)}`
      : counted,
  };
  if (!shown.length && moreCount)
    return {
      ...counts,
      countLabel: counted,
      ...farResults(moreCount, unconfirmed, conditioned),
    };
  // More datasets match the filters than the ones that came with the reply.
  return hasMore && relevant === null
    ? { ...counts, ...firstResults(shown.length) }
    : counts;
}

function firstResults(count: number) {
  const m = getMessages();
  const label = m.firstResults(count);
  return {
    firstLabel: label,
    countLabel: label,
    shortCount: `${String(count)} ${m.resultCountGeneral(count)}`,
  };
}

/** The words for a list whose datasets are all far from the topic or unsure. */
function farResults(count: number, unconfirmed: number, conditioned: boolean) {
  const m = getMessages();
  // Nobody has to unfold the only cards that there are.
  const folded = { nothingClose: true, moreLabel: "" };
  if (unconfirmed)
    return {
      ...folded,
      farLabel: m.noCloseMatch(count),
      shortCount: m.closestCount(count),
    };
  return {
    ...folded,
    weakerTitle: "",
    farLabel: conditioned ? m.fartherMatch(count) : m.noCloseMatch(count),
    shortCount: conditioned
      ? `${String(count)} ${m.resultCountConfirmed(count)}`
      : m.closestCount(count),
  };
}

export type ResultSections = ReturnType<typeof resultSections>;

export function mapCounts(search: Search, sections: ResultSections) {
  const { mapArea, locationCount, unknownLocationCount } = sections;
  if (!mapArea || !unknownLocationCount) return "";
  const m = getMessages();
  const place = search.applied_conditions?.place;
  const town =
    place && /^county:\d{8}$/.test(place) ? areaLabel(place, m) : undefined;
  return m.mapResultCounts(
    Boolean(place?.startsWith("bbox:")),
    locationCount,
    unknownLocationCount,
    town,
  );
}

function emptyWords(words: TurnResult["search_words"]) {
  const translation = words?.translation;
  return {
    emptyWords:
      translation && translation !== words.your_words
        ? getMessages().searchedWords(words.your_words, translation)
        : undefined,
    missingPhrase:
      words?.missing_phrases.length === 1
        ? words.missing_phrases[0]
        : undefined,
  };
}

function emptyState(
  search: Search,
  conditioned: boolean,
  incomplete: boolean,
  hasRemoval: boolean,
  result?: TurnResult,
) {
  const unknown = search.condition_counts?.unknown;
  const uncertainEmpty =
    search.cards.length === 0 &&
    !incomplete &&
    (Boolean(unknown) ||
      search.warnings.includes("unknown_condition_results_retained"));
  return {
    uncertainEmpty,
    ...emptyWords(
      search.cards.length || incomplete ? undefined : result?.search_words,
    ),
    emptyMessage: uncertainEmpty
      ? getMessages().uncertainEmpty(unknown)
      : emptyMessage(search, conditioned, incomplete, hasRemoval),
  };
}

function emptyMessage(
  search: Search,
  conditioned: boolean,
  incomplete: boolean,
  hasRemoval: boolean,
): string {
  if (search.cards.length) return "";
  const m = getMessages();
  if (keywordOnly(search)) return m.noKeywordResults;
  if (search.warnings.includes("file_browse_verification_unavailable"))
    return m.fileBrowseVerificationUnavailable;
  if (!conditioned && search.warnings.includes("condition_filter_unavailable"))
    return m.onlyFilterUnavailable;
  if (incomplete) return m.incompleteSearch;
  if (!conditioned) return m.noResults;
  return filteredMessage(search.filter_suggestions, hasRemoval);
}

function filteredMessage(
  offers: Search["filter_suggestions"],
  hasRemoval: boolean,
) {
  const m = getMessages();
  if (offers?.length === 0) return m.noHelpfulRemoval;
  if (offers && hasRemoval) return m.tryRemovingFilter;
  return m.noFilteredResults;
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
