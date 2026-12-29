// What the page says when a search was loaded again, was lost or has ended.
import type { Session } from "../api/endpoints";
import type { TurnReconciliation } from "../api/turn";
import type { LocalizedText } from "../locale";
import { localize } from "../locale";
import type { Attempt, Retry } from "./attempt";
import type { ResumedSearch } from "./resume-after-reload";

export type Notice = {
  message: LocalizedText;
  tone: "error" | "info";
} & (
  | { retry?: Retry; reset?: never; resume?: never }
  | {
      // The attempt whose answer can still be looked for.
      reset: { lookup?: Attempt };
      retry?: never;
      resume?: boolean;
    }
);

export function reloadFailed(sendWhenReady = false): Notice {
  return {
    message: (m) =>
      sendWhenReady
        ? m.reloadUnavailable + " " + m.accessNotSent
        : m.reloadUnavailable,
    tone: "error",
    reset: {},
    resume: true,
  };
}

export function lookupMessage(sent?: TurnReconciliation): LocalizedText {
  if (!sent || "reply" in sent) return (m) => m.replyUnknown;
  if ("committedVersion" in sent) return (m) => m.turnResultMissing;
  if (sent.uncommitted === "unknown") return (m) => m.replyUnknown;
  if (sent.uncommitted === "not_admitted") return (m) => m.turnNotAdmitted;
  return (m) => m.turnUnavailable;
}

export function restoredNotice(
  saved: ResumedSearch,
  refreshing: boolean,
  cancelled: boolean,
): Notice {
  if (cancelled) return { tone: "info", message: (m) => m.stoppedUnsent };
  if (saved.reply) return { tone: "info", message: (m) => m.replyRecovered };
  if (saved.topK && !saved.summary)
    return { tone: "info", message: lookupMessage(saved.sent) };
  return {
    message: (m) => (refreshing ? m.searchUpdated : m.resumedSearch),
    tone: "info",
  };
}

export function turnLimit(current: Session, outcome: Notice | null = null) {
  if (current.version < current.max_turns) return outcome;
  return {
    message: (m) =>
      outcome ? `${localize(outcome.message, m)} ${m.turnLimit}` : m.turnLimit,
    tone: "error",
    reset: {},
  } satisfies Notice;
}
