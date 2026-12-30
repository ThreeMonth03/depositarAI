import type { TurnResult } from "../api/endpoints";
import type { ConditionEdit } from "../api/turn";
import { isMapArea } from "../map-area";
import { type SearchMessage, searchOfVersion, searchState } from "./messages";

const DEFAULT_RESULT_LIMIT = 10;
export const EXPANDED_RESULT_LIMIT = 20;

export function isResultLimit(value: string) {
  return (
    value === String(DEFAULT_RESULT_LIMIT) ||
    value === String(EXPANDED_RESULT_LIMIT)
  );
}

function committedArea(
  messages: readonly SearchMessage[],
  edit?: ConditionEdit,
) {
  const source =
    edit?.op === "restore"
      ? searchOfVersion(messages, edit.version)
      : [...messages].reverse().find(searchState);
  return searchState(source)?.place;
}

export function resultLimit(
  messages: readonly SearchMessage[],
  edit?: ConditionEdit,
): number {
  const mapSearch =
    isMapArea(committedArea(messages, edit)) ||
    (edit && "value" in edit && edit.value.group === "place");
  return edit?.op === "repeat" || mapSearch
    ? EXPANDED_RESULT_LIMIT
    : DEFAULT_RESULT_LIMIT;
}

export function canLoadMore(
  source: SearchMessage,
  search: NonNullable<TurnResult["search"]>,
) {
  return (
    source.requestedTopK === DEFAULT_RESULT_LIMIT &&
    search.cards.length === DEFAULT_RESULT_LIMIT &&
    (search.more_relevant ??
      (search.relevant_count === null ||
        search.relevant_count >= search.cards.length))
  );
}
