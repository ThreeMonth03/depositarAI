import { consentVersion } from "../api/endpoints";
import limits from "../generated/limits";
import { getLocale, getRequestedLocale } from "../locale";
import type { Alternate, Question } from "./question-texts";

const redirectKey = "depositar.verification.redirectedAt";
const textKey = "depositar.verification.query";
const replayKeyPrefix = "depositar.verification.replay.";
const cooldownMs = 10 * 60 * 1000;
const replayWindowMs = limits.resendMinutes * 60 * 1000;

type Search = {
  query: string;
  agent?: string;
  followUp?: Question;
  capture?: boolean;
};
export type PendingQuery = Search & {
  id: string;
  leftAt: number;
  capture: boolean;
};
/** Both texts of the box. Only the visitor sends them. */
type PendingDraft = {
  draft: string;
  agent?: string;
  behind?: Alternate;
};

function redirectedRecently() {
  const timestamp = Number(sessionStorage.getItem(redirectKey));
  return timestamp > 0 && Date.now() - timestamp < cooldownMs;
}

export function canAutomaticallyVerify() {
  try {
    return !redirectedRecently();
  } catch {
    return false;
  }
}

export function startVerification(
  automatic: boolean,
  text?: Search | PendingDraft | null,
) {
  try {
    if (automatic && redirectedRecently()) return "blocked";
    sessionStorage.removeItem(textKey);
    const leftAt = Date.now();
    const pending =
      text && "query" in text
        ? {
            ...text,
            capture: text.capture === true,
            consentVersion: text.capture ? consentVersion : undefined,
            id: crypto.randomUUID(),
            leftAt,
          }
        : text;
    if (pending) sessionStorage.setItem(textKey, JSON.stringify(pending));
    // Start the cooldown after saving any pending text.
    sessionStorage.setItem(redirectKey, String(leftAt));
    if (pending && "id" in pending) registerReplay(pending);
  } catch {
    clearVerificationText();
    if (text) return "storage-unavailable";
    // Without a tab-scoped cooldown an automatic redirect could loop.
    if (automatic) return "blocked";
  }
  // Back can restore an older URL after a language change in Help.
  window.location.replace(
    getRequestedLocale() ? `/verify?lang=${getLocale()}` : "/verify",
  );
  return "leaving";
}

/** The page can still take text until the check replaces it. A question that
 * waits for the check keeps its ID and its time.
 */
export function updateVerificationText(
  typed: PendingDraft | null,
  followUp: (question: Question) => Question | undefined,
) {
  try {
    const stored = sessionStorage.getItem(textKey);
    const pending = JSON.parse(stored ?? "{}") as Partial<PendingQuery>;
    const { query, agent } = pending;
    const text = query
      ? { ...pending, followUp: followUp({ text: query, agent }) }
      : typed;
    if (text) sessionStorage.setItem(textKey, JSON.stringify(text));
    else sessionStorage.removeItem(textKey);
  } catch {
    // Storage may be disabled. What was saved before stays.
  }
}

export function clearVerificationText() {
  try {
    sessionStorage.removeItem(textKey);
  } catch {
    // Storage may be disabled.
  }
}

function savedQuestion(value?: Partial<Alternate>): Question | undefined {
  if (typeof value?.text !== "string") return undefined;
  return { text: value.text, agent: value.agent };
}

/** Without its original, a previous question counts as unsent text. */
function savedAlternate(value?: Partial<Alternate>): Alternate | undefined {
  const question = savedQuestion(value);
  return question && { ...question, isDraft: value?.isDraft === true };
}

export function takeVerificationText(): PendingQuery | PendingDraft | null {
  if (location.pathname !== "/") return null;
  try {
    const stored = sessionStorage.getItem(textKey);
    if (!stored) return null;
    sessionStorage.removeItem(textKey);
    try {
      const pending: Partial<
        PendingQuery & PendingDraft & { consentVersion: string }
      > = JSON.parse(stored);
      if (typeof pending?.draft === "string")
        return {
          draft: pending.draft,
          agent: pending.agent,
          behind: savedAlternate(pending.behind),
        };
      if (
        typeof pending?.query === "string" &&
        typeof pending.id === "string" &&
        typeof pending.leftAt === "number" &&
        Number.isFinite(pending.leftAt)
      )
        return {
          query: pending.query,
          capture:
            pending.capture === true &&
            pending.consentVersion === consentVersion,
          agent: pending.agent,
          followUp: savedQuestion(pending.followUp),
          id: pending.id,
          leftAt: pending.leftAt,
        };
    } catch {
      // Older tabs stored only the text. It can still be restored as a draft.
    }
    return { draft: stored };
  } catch {
    return null;
  }
}

export function returnedFromVerification() {
  const navigation = performance.getEntriesByType("navigation")[0] as
    PerformanceNavigationTiming | undefined;
  // The same-origin verifier and proof endpoint redirect to /. A direct visit
  // after an error has no redirect, even if the old guest cookie is accepted.
  return (
    navigation?.type === "navigate" &&
    navigation.redirectCount > 0 &&
    new URL(navigation.name).pathname === "/"
  );
}

export function canReplay(pending: PendingQuery) {
  const elapsed = Date.now() - pending.leftAt;
  return !!pending.id && elapsed >= 0 && elapsed < replayWindowMs;
}

function registerReplay(pending: PendingQuery) {
  try {
    for (const key of Object.keys(localStorage)) {
      if (
        key.startsWith(replayKeyPrefix) &&
        pending.leftAt - Number(localStorage.getItem(key)) >= replayWindowMs
      )
        localStorage.removeItem(key);
    }
    localStorage.setItem(replayKeyPrefix + pending.id, String(pending.leftAt));
  } catch {
    // A tab can still restore its draft without shared storage.
  }
}

export async function claimReplay(pending: PendingQuery) {
  try {
    // Opener-created tabs can copy sessionStorage. Use a shared one-time
    // permit so only one copy of the query can be sent.
    const key = replayKeyPrefix + pending.id;
    return await navigator.locks.request(key, { ifAvailable: true }, (lock) => {
      if (!lock || localStorage.getItem(key) === null) return false;
      localStorage.removeItem(key);
      return true;
    });
  } catch {
    return false;
  }
}
