import { catalogFields } from "../api";
import type { TurnResult } from "../api";
import { isMapArea } from "../map-area";

type Search = NonNullable<TurnResult["search"]>;

// Index of the first weaker result, or null when every card is relevant or
// the reranker did not score this search.
export function weakFrom(search: Search): number | null {
  const relevant = search.relevant_count;
  return relevant !== null && relevant < search.cards.length ? relevant : null;
}

// Whether this search applied any committed condition.
export function conditionsApplied(search: Search): boolean {
  const applied = search.applied_conditions;
  return Boolean(
    applied?.time ||
    applied?.formats ||
    applied?.extensions ||
    catalogFields.some((field) => applied?.[field]),
  );
}

export function resultCount(search: Search) {
  if (conditionsApplied(search) || isMapArea(search.applied_conditions?.place))
    return {
      count: search.cards.filter((card) => card.condition_status === "match")
        .length,
      label: "筆確認符合",
    };
  if (search.relevant_count !== null)
    return { count: search.relevant_count, label: "筆高度相關" };
  return { count: search.cards.length, label: "筆搜尋結果" };
}

export function resultSummary(search: Search): string {
  if (search.cards.length === 0)
    return conditionsApplied(search)
      ? "這組條件沒有找到資料。可以放寬條件再試。"
      : "沒有找到資料。可以換個關鍵字再試。";
  return "";
}
