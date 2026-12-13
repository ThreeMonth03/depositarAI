import { catalogFields } from "../api";
import type { Card, TurnResult } from "../api";
import { isMapArea } from "../map-area";

type Search = NonNullable<TurnResult["search"]>;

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

export function resultSections(search: Search, comparisonVisibleCount = 0) {
  const { cards, relevant_count: relevant } = search;
  const mapArea = isMapArea(search.applied_conditions?.place);
  const conditioned = conditionsApplied(search) || mapArea;
  const visibleCount = Math.max(
    relevant ?? cards.length,
    comparisonVisibleCount,
  );
  const primary: number[] = [];
  const weaker: number[] = [];
  const pending: number[] = [];
  const noLocation: number[] = [];
  for (const [index, card] of cards.entries()) {
    if (mapArea && card.condition_parts.place === "unknown")
      noLocation.push(index);
    else if (conditioned && card.condition_status !== "match")
      pending.push(index);
    else if (index >= visibleCount) weaker.push(index);
    else primary.push(index);
  }
  const duplicates = groupDuplicates(cards, [
    ...primary,
    ...weaker,
    ...pending,
    ...noLocation,
  ]);
  const representatives = (indexes: number[]) =>
    indexes.filter((index) => duplicates.has(index));
  const shown = representatives(primary);
  const label =
    relevant !== null
      ? shown.some((index) => index >= relevant)
        ? "筆搜尋結果"
        : "筆高度相關"
      : conditioned
        ? "筆確認符合"
        : "筆搜尋結果";
  return {
    primary: shown,
    weaker: representatives(weaker),
    pending: representatives(pending),
    noLocation: representatives(noLocation),
    duplicates,
    label,
    mapArea,
    relevant,
  };
}

export function resultCount(search: Search, comparisonVisibleCount?: number) {
  const { primary, label } = resultSections(search, comparisonVisibleCount);
  return { count: primary.length, label };
}

export function resultSummary(search: Search): string {
  if (search.cards.length === 0)
    return conditionsApplied(search)
      ? "這組條件沒有找到資料。可以放寬條件再試。"
      : "沒有找到資料。可以換個關鍵字再試。";
  return "";
}

/** Preserve the source indexes used by citations and result feedback. */
export function groupDuplicates(
  cards: readonly Pick<Card, "presentation">[],
  order: readonly number[] = cards.map((_, index) => index),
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
