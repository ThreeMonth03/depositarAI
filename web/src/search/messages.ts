import type {
  ConditionEditor,
  OverviewSentence,
  ReportInteraction,
  TurnResult,
} from "../api/endpoints";
import type { PublicSavedSearch } from "../generated/public-types";
import type { Locale, LocalizedText } from "../locale";
import type { ResultExportSnapshot } from "./export";

export type OverviewView =
  | { state: "offered" }
  /** There is no summary, and nobody had asked for one. */
  | { state: "none" }
  | { state: "loading"; manual?: "offer" | "retry"; stop?: () => void }
  | {
      state: "ready";
      locale: Locale;
      sentences: OverviewSentence[];
    }
  | {
      state: "failed";
      message: LocalizedText;
      /** The same message when only so many seconds are left. */
      waiting?: (left: number) => LocalizedText;
      retry: boolean;
      until?: number | null;
    };

export type SearchMessage = {
  id: string;
  role: "user" | "assistant";
  text: string;
  question?: string;
  editedFilters?: boolean;
  localizedText?: LocalizedText;
  afterDistress?: boolean;
  result?: TurnResult;
  requestId?: string;
  searchVersion?: number;
  savedSearch?: PublicSavedSearch;
  expandedResults?: "added" | "updated";
  requestedTopK?: number;
  conditionEditor?: ConditionEditor | null;
  removedBox?: string;
  exportSnapshot?: ResultExportSnapshot | null;
  overview?: OverviewView;
  reportInteraction?: ReportInteraction;
  stopped?: boolean;
  superseded?: { overview?: OverviewView };
};

/** The topic and filters of a search. After a reload, only these are left. */
export function searchState(message?: SearchMessage) {
  return (message?.savedSearch ?? message?.result)?.state;
}

/** The last reply with a list. A restored search without one doesn’t count. */
export function lastSearchReply<T extends { result?: TurnResult }>(
  messages: readonly T[],
) {
  return messages.filter(({ result }) => result?.search).at(-1);
}

export function searchOfVersion(
  messages: readonly SearchMessage[],
  version: number,
) {
  return messages.find((item) => item.searchVersion === version);
}
