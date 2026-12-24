import type {
  ConditionTools,
  OverviewSentence,
  ReportInteraction,
  TurnResult,
} from "../api/endpoints";
import type { LocalizedText } from "../locale";
import type { ResultExportSnapshot } from "./export";

export type OverviewView =
  | { state: "loading" }
  | { state: "ready"; sentences: OverviewSentence[] }
  | { state: "failed"; message: LocalizedText; retry: boolean };

export type SearchMessage = {
  id: string;
  role: "user" | "assistant";
  text: string;
  localizedText?: LocalizedText;
  result?: TurnResult;
  expandedResults?: boolean;
  requestedTopK?: number;
  conditionTools?: ConditionTools | null;
  exportSnapshot?: ResultExportSnapshot | null;
  overview?: OverviewView;
  reportInteraction?: ReportInteraction;
  stopped?: boolean;
};
