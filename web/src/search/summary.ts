import type { TurnResult } from "../api";

type Search = NonNullable<TurnResult["search"]>;

// Index of the first weaker result, or null when every card is relevant or
// the reranker did not score this search.
export function weakFrom(search: Search): number | null {
  const relevant = search.relevant_count;
  return relevant !== null && relevant < search.cards.length ? relevant : null;
}

// One honest sentence about what this search found.
export function resultSummary(search: Search | null): string {
  const total = search?.cards.length ?? 0;
  if (!search || total === 0) return "這次沒有找到結果，可以試著調整條件。";
  const relevant = search.relevant_count;
  if (relevant === null)
    return `這次找到 ${total} 筆資料，看看有沒有適合你的。`;
  const filtered = search.applied_conditions != null;
  if (relevant === 0)
    return filtered
      ? "沒有找到和這次描述明顯相關、又符合條件的資料。下面是關聯較弱的結果，可以放寬時間或格式，或換個說法再試。"
      : "沒有找到和這次描述明顯相關的資料。下面是關聯較弱的結果，可以換個說法再試。";
  const confirmed = search.cards
    .slice(0, relevant)
    .filter((card) => card.condition_status === "match").length;
  let text = `找到 ${relevant} 筆相關資料`;
  if (filtered)
    text +=
      confirmed === relevant
        ? "，都確定符合條件"
        : confirmed === 0
          ? "，但時間或格式還無法確認是否符合條件"
          : `，其中 ${confirmed} 筆確定符合條件`;
  text += "。";
  const weak = total - relevant;
  if (weak > 0) text += `另有 ${weak} 筆關聯較弱的結果。`;
  return text;
}
