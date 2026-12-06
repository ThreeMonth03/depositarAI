import type { TurnResult } from "../api";

type Search = NonNullable<TurnResult["search"]>;

// Index of the first weaker result, or null when every card is relevant or
// the reranker did not score this search.
export function weakFrom(search: Search): number | null {
  const relevant = search.relevant_count;
  return relevant !== null && relevant < search.cards.length ? relevant : null;
}

// Whether this search ran at least one time, format or extension filter.
export function conditionsApplied(search: Search): boolean {
  const applied = search.applied_conditions;
  return Boolean(applied?.time || applied?.formats || applied?.extensions);
}

function relevanceSentence(search: Search): string {
  const total = search.cards.length;
  const relevant = search.relevant_count;
  if (relevant === null)
    return `這次找到 ${total} 筆資料，看看有沒有適合你的。`;
  if (relevant === 0)
    return `沒有找到和這次描述明顯相關的資料，可以換個說法再試。${total} 筆關聯較弱的結果預設收合。`;
  const weak = total - relevant;
  return `找到 ${relevant} 筆相關資料。${weak > 0 ? `另有 ${weak} 筆關聯較弱的結果，預設收合。` : ""}`;
}

// Kept apart from relevance: a related dataset may lack the metadata that
// confirms a condition, and that is not a mismatch.
function conditionSentence(search: Search): string {
  if (!conditionsApplied(search)) return "";
  const total = search.cards.length;
  const confirmed = search.cards.filter(
    (card) => card.condition_status === "match",
  ).length;
  if (confirmed === total) return "列出的結果都確定符合篩選條件。";
  if (confirmed === 0)
    return "篩選條件方面，列出的結果都還無法確認是否符合，原因見結果上方說明。";
  return `篩選條件方面，${confirmed} 筆確定符合，${total - confirmed} 筆待確認。`;
}

// One sentence about relevance, then one about the filters.
export function resultSummary(search: Search | null): string {
  if (!search || search.cards.length === 0)
    return "這次沒有找到結果，可以試著調整條件。";
  return relevanceSentence(search) + conditionSentence(search);
}
