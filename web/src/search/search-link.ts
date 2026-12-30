import type { TurnResult } from "../api/endpoints";
import { namesSubject } from "../crisis-lines";
import { conditionChips } from "../result-conditions";
import type { SearchMessage } from "./messages";
import { questionFromFilters } from "./question-from-filters";
import { questionForSearch } from "./question-texts";

/** The question that a link to this search carries, if it can carry one. */
export type SearchLink = {
  text: string;
  tooLong: boolean;
  leftOut: string[];
};

/**
 * A search that understood the question gives a new one with its filters. A
 * site without a language model, or a search that failed in part, only has the
 * words that the visitor typed.
 */
export function searchLink(
  { question, editedFilters }: SearchMessage,
  result: TurnResult,
  literal?: boolean,
): SearchLink | undefined {
  if (!literal && result.status === "ok") {
    const { text, tooLong, omitted, notApplied } = questionFromFilters(
      result.state,
      result.search,
    );
    if (namesSubject(text)) return undefined;
    return {
      text,
      tooLong,
      leftOut: [...new Set([...notApplied, ...omitted])],
    };
  }
  if (!question || namesSubject(question)) return undefined;
  // The typed words name their own filters, but not those of the buttons.
  const added = literal || editedFilters ? conditionChips(result.state) : [];
  return {
    text: questionForSearch(question),
    tooLong: false,
    leftOut: added.map(({ label }) => label()),
  };
}
