import type { TurnResult } from "../api/endpoints";
import type { ConditionEdit } from "../api/turn";
import type { ConditionChip } from "../condition-editor";
import { namesSubject, searchHasHelp } from "../crisis-lines";
import { literalText } from "../literal-text";
import type { Messages } from "../locale-zh-tw";
import { isAreaPreference } from "../map-area";
import { hasChangedConditions, resultChips } from "../result-conditions";
import type { NewAttempt } from "./attempt";
import {
  lastSearchReply,
  type SearchMessage,
  searchOfVersion,
} from "./messages";
import { isValueSearch } from "./notices";
import { questionFromFilters } from "./question-from-filters";
import { questionWithoutQuotes } from "./question-texts";
import { canLoadMore } from "./result-limits";
import { type ResultSections, resultSections } from "./result-sections";

type Search = NonNullable<TurnResult["search"]>;

export type ResultView = {
  result: TurnResult & { search: Search };
  requestId?: string;
  sections: ResultSections;
  filters: ReturnType<typeof resultFilters>;
  /** What the list answers now, if the typed question says something else. */
  editQuestion?: string;
  editOmissions?: string[];
  unquotedQuestion?: string;
  current: boolean;
  replaced: boolean;
  previousId?: string;
  nextId?: string;
  summaryLink?: string;
  announce: boolean;
  canRetry: boolean;
  showMore: boolean;
  /** Whether it came with the newest reply, which holds the conditions. */
  isLatestReply: boolean;
};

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
  return "#" + overviewAnchor(id);
}

function announceSummary(message: SearchMessage, announcing?: SearchMessage) {
  return (
    message === announcing ||
    (message.superseded !== undefined &&
      message.overview !== message.superseded.overview)
  );
}

function suggestedChoices(
  chips: ConditionChip[],
  search: Search,
  editor?: SearchMessage,
) {
  const preference = isAreaPreference(editor?.result?.state.place);
  const available = chips.flatMap(({ group, label, id }) =>
    id && (group !== "place" || !preference) ? [{ group, label, id }] : [],
  );
  const offers = search.filter_suggestions ?? [];
  const topicOnlyOffer = editor && offers.find(({ group }) => group === "all");
  const choices = offers.flatMap(({ group, count, example }) => {
    const chip = available.find((item) => item.group === group);
    return chip ? [{ ...chip, count, example }] : [];
  });
  return { choices, topicOnlyOffer };
}

/** The topic, unless the question above the list says it already. */
function topicOf({ state, status }: TurnResult, question = "") {
  const says = literalText(question).includes(literalText(state.topic));
  return status !== "ok" || says ? "" : state.topic;
}

function resultFilters(
  result: ResultView["result"],
  latestReply?: SearchMessage,
  question?: string,
) {
  const { search } = result;
  const editor =
    latestReply?.conditionEditor && latestReply.result
      ? latestReply
      : undefined;
  const { chips, appliedCount } = resultChips(
    result,
    editor?.conditionEditor?.ids,
    editor?.result?.state,
  );
  return {
    chips,
    appliedCount,
    relaxChoices: suggestedChoices(chips, search, editor),
    topic: topicOf(result, question),
    unconfirmed:
      search.cards.length > 0 &&
      !search.cards.some((card) => card.condition_status === "match"),
  };
}

function resultDetails(
  result: ResultView["result"],
  current: boolean,
  latestReply?: SearchMessage,
  question?: string,
  typed?: string,
) {
  const filters = resultFilters(
    result,
    current ? latestReply : undefined,
    typed,
  );
  const sections = resultSections(
    result.search,
    result.comparison_visible_count,
    result,
  );
  // Without a condition no result can be "confirmed".
  filters.unconfirmed &&= sections.conditioned;
  return {
    sections,
    filters,
    unquotedQuestion: questionWithoutQuotes(
      current ? question : undefined,
      sections.missingPhrase,
    ),
  };
}

function editWording(message: SearchMessage, result: ResultView["result"]) {
  if (!message.editedFilters && message.question !== undefined)
    return { editQuestion: message.question };
  const { text, omitted } = questionFromFilters(result.state, result.search);
  return { editQuestion: text, editOmissions: omitted };
}

function resultView(
  message: SearchMessage,
  result: ResultView["result"],
  current: boolean,
  replaced: boolean,
  visible: boolean,
  announcing: SearchMessage | undefined,
  latestReply: SearchMessage | undefined,
): ResultView {
  const { search, status } = result;
  const isLatestReply = message === latestReply;
  const { editQuestion, editOmissions } = editWording(message, result);
  return {
    result,
    requestId: message.requestId,
    ...resultDetails(
      result,
      current,
      latestReply,
      editQuestion,
      message.question,
    ),
    editQuestion,
    editOmissions,
    current,
    replaced,
    summaryLink: visible ? summaryLink(message) : undefined,
    announce: current && announceSummary(message, announcing),
    canRetry: current && canRequestSummary(message.overview),
    showMore: isLatestReply && status === "ok" && canLoadMore(message, search),
    isLatestReply,
  };
}

function linkLists(
  results: Map<string, ResultView>,
  openResults: ReadonlySet<string>,
) {
  // Link the messages that still have cards, even if the server has
  // since dropped their filters. Only open lists show navigation.
  let newer: { id: string; view: ResultView; visible: boolean } | undefined;
  for (const [id, view] of results) {
    if (view.replaced || (!view.current && !view.result.search.cards.length))
      continue;
    const visible = view.current || openResults.has(id);
    if (newer?.visible) newer.view.previousId = id;
    if (visible) view.nextId = newer?.id;
    newer = { id, view, visible };
  }
}

function editableQuestion(newestFirst: SearchMessage[]) {
  if (newestFirst[0]?.result?.status === "rejected") return undefined;
  return newestFirst.find(
    (item) => item.role === "user" && item.text && !item.localizedText,
  );
}

/** "Edit" beside the typed question brings that one back already. */
function leaveToEdit(view: ResultView, typed?: SearchMessage) {
  if (view.editQuestion === typed?.text) delete view.editQuestion;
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
  // Only its filters can change. It can also be a text without a list.
  const latestReply = newestFirst.find((item) => item.role === "assistant");
  const latestQuestion = editableQuestion(newestFirst);
  let replaced = false;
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
      announcing,
      latestReply,
    );
    leaveToEdit(view, latestQuestion);
    results.set(id, view);
    // Load more replaces the preceding list, even if it was open.
    replaced = Boolean(message.expandedResults);
  }
  linkLists(results, openResults);
  return {
    messages,
    latest,
    latestQuestion,
    announcing,
    latestResult,
    latestReply,
    results,
  };
}

function ordinaryList(result: TurnResult) {
  return (
    result.status === "ok" &&
    !!result.search &&
    !result.answer &&
    !result.catalog_count &&
    !result.comparison_visible_count &&
    !result.version_resource &&
    !result.catalog_sources?.length &&
    !result.quotes?.length
  );
}

function precedingSearch(messages: SearchMessage[]) {
  const previous = messages
    .slice(0, -1)
    .reverse()
    // Without a result, it is a saved search or an answer that got lost.
    .find(({ role, result }) =>
      result ? result.search : role === "assistant",
    );
  // A recovered reply may also appear in the server's list of searches.
  if (previous?.searchVersion !== messages.at(-1)?.searchVersion)
    return previous;
  return undefined;
}

export function undoTarget(
  { messages, latest }: ReturnType<typeof selectTurns>,
  versions: number[],
) {
  if (!latest?.result || latest.expandedResults) return undefined;
  const { result } = latest;
  if (!ordinaryList(result) || isValueSearch(result)) return undefined;
  if (!hasChangedConditions(result.changes)) return undefined;
  // Find the predecessor before checking availability. An older search
  // cannot stand in for a missing one, even if its filters look similar.
  const previous = precedingSearch(messages);
  return versions.includes(previous?.searchVersion ?? 0) ? previous : undefined;
}

function hasColumns(card: Search["cards"][number]) {
  if (card.rank !== undefined && card.rank !== 1) return false;
  return card.resource_context.some(
    (file) => file.format === "CSV" && file.columns.some((name) => name.trim()),
  );
}

export function followUpPlaceholder(
  { latest, results }: ReturnType<typeof selectTurns>,
  m: Messages,
) {
  const view = latest && results.get(latest.id);
  if (
    view?.current &&
    ordinaryList(view.result) &&
    view.sections.primary[0] === 0 &&
    hasColumns(view.result.search.cards[0])
  )
    return m.firstColumnsQuestion;
  return m.followUpPlaceholder;
}

/** A filter button supplies a label, not a question. A reloaded search
 * has only its saved state, so the caller can use the applied filters.
 */
export function originalQuestion(
  messages: SearchMessage[],
  { text, edit }: Pick<NewAttempt, "text" | "edit">,
) {
  return edit ? searchSource(messages, edit)?.question : text;
}

function searchSource(messages: SearchMessage[], edit: ConditionEdit) {
  if (edit.op === "restore") return searchOfVersion(messages, edit.version);
  return lastSearchReply(messages);
}

export function manualEdit(messages: SearchMessage[], edit?: ConditionEdit) {
  if (!edit) return false;
  if (edit.op === "repeat" || edit.op === "restore")
    return searchSource(messages, edit)?.editedFilters;
  return true;
}

export function searchNeedsHelp(
  messages: SearchMessage[],
  { text, edit }: Pick<NewAttempt, "text" | "edit">,
) {
  if (!edit) {
    const typed = messages.filter(({ role }) => role === "user").at(-1);
    return (
      namesSubject(text) || !!(typed?.text === text && typed.afterDistress)
    );
  }
  const source = searchSource(messages, edit);
  return !!source && searchHasHelp(source);
}

/** Load more keeps the change summary and compares cards with the same list. */
export function repeatResult(
  messages: { result?: TurnResult }[],
  result: TurnResult,
  edit?: ConditionEdit,
): Pick<SearchMessage, "expandedResults"> & { result: TurnResult } {
  if (edit?.op !== "repeat") return { result };
  const previous = lastSearchReply(messages)?.result;
  const shown = { changes: previous?.changes, ...result };
  if (result.status !== "ok") return { result: shown };
  return { result: shown, expandedResults: expansion(previous, result) };
}

function expansion(previous: TurnResult | undefined, result: TurnResult) {
  const prior = new Set(previous?.search?.cards.map((c) => c.dataset_id));
  return prior.size &&
    result.search?.cards.some((c) => !prior.has(c.dataset_id))
    ? "added"
    : "updated";
}
