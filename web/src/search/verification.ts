const redirectKey = "depositar.verification.redirectedAt";
const queryKey = "depositar.verification.query";
const replayKeyPrefix = "depositar.verification.replay.";
const cooldownMs = 10 * 60 * 1000;
const replayWindowMs = 2 * 60 * 1000;

type PendingQuery = { query: string; id: string; leftAt: number };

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

export function startVerification(automatic: boolean, query?: string) {
  try {
    if (automatic && redirectedRecently()) return "blocked";
    sessionStorage.removeItem(queryKey);
    const leftAt = Date.now();
    const pending = query ? { query, id: crypto.randomUUID(), leftAt } : null;
    if (pending) sessionStorage.setItem(queryKey, JSON.stringify(pending));
    // Only successful writes of the pending query start a new cooldown.
    sessionStorage.setItem(redirectKey, String(leftAt));
    if (pending) registerReplay(pending);
  } catch {
    clearVerificationQuery();
    if (query) return "storage-unavailable";
    // Without a tab-scoped cooldown an automatic redirect could loop.
    if (automatic) return "blocked";
  }
  window.location.replace("/verify");
  return "leaving";
}

export function clearVerificationQuery() {
  try {
    sessionStorage.removeItem(queryKey);
  } catch {
    // Storage may be disabled.
  }
}

export function takeVerificationQuery(): PendingQuery | null {
  if (location.pathname !== "/") return null;
  try {
    const stored = sessionStorage.getItem(queryKey);
    if (!stored) return null;
    sessionStorage.removeItem(queryKey);
    try {
      const pending: PendingQuery = JSON.parse(stored);
      if (
        typeof pending?.query === "string" &&
        typeof pending.id === "string" &&
        Number.isFinite(pending.leftAt)
      )
        return pending;
    } catch {
      // Older tabs stored only the text. It can still be restored as a draft.
    }
    return { query: stored, id: "", leftAt: 0 };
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

export function canReplay(pending: PendingQuery, arrivedAt: number) {
  const elapsed = arrivedAt - pending.leftAt;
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
