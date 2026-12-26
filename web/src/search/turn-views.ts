import type { TurnResult } from "../api/endpoints";
import type { ConditionEdit } from "../api/turn";
import { namesSubject, searchHasHelp } from "../crisis-lines";
import type { Messages } from "../locale-zh-tw";
import type { NewAttempt } from "./attempt";
import type { SearchMessage } from "./messages";
import { canLoadMore } from "./result-limits";
import { type ResultSections, resultSections } from "./result-sections";

type Search = NonNullable<TurnResult["search"]>;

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

function editableQuestion(newestFirst: SearchMessage[]) {
  if (newestFirst[0]?.result?.status === "rejected") return undefined;
  return newestFirst.find(
    (item) => item.role === "user" && item.text && !item.localizedText,
  );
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
  return {
    messages,
    latest,
    latestQuestion: editableQuestion(newestFirst),
    announcing,
    latestResult,
    conditionTurn,
    results,
  };
}

function ordinaryList(result: TurnResult) {
  return (
    result.status === "ok" &&
    !result.answer &&
    !result.catalog_count &&
    !result.comparison_visible_count &&
    !result.version_resource &&
    !result.catalog_sources?.length &&
    !result.quotes?.length
  );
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
 * has only its saved state, so the caller can fall back to its topic.
 */
export function questionForSearch(
  messages: SearchMessage[],
  { text, edit }: Pick<NewAttempt, "text" | "edit">,
) {
  return edit ? searchSource(messages, edit)?.question : text;
}

function searchSource(messages: SearchMessage[], edit: ConditionEdit) {
  if (edit.op === "restore")
    return messages.find((item) => item.searchVersion === edit.version);
  return previousSearch(messages);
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

function previousSearch<T extends { result?: TurnResult }>(messages: T[]) {
  return messages.filter((message) => message.result?.search).at(-1);
}

export function expandedResults(
  messages: { result?: TurnResult }[],
  result: TurnResult,
) {
  const last = previousSearch(messages);
  const prior = new Set(last?.result?.search?.cards.map((c) => c.dataset_id));
  return prior.size &&
    result.search?.cards.some((c) => !prior.has(c.dataset_id))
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
