import { catalogFields } from "../api";
import type { TurnResult } from "../api";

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

export function resultSummary(search: Search): string {
  if (search.cards.length === 0)
    return conditionsApplied(search)
      ? "這組條件沒有找到資料。可以放寬條件再試。"
      : "沒有找到資料。可以換個關鍵字再試。";
  if (search.relevant_count === 0)
    return "沒有找到明顯相關的資料。可以換個關鍵字再試。";
  return "";
}
