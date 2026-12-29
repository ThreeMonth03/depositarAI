// How long to wait before the same request goes out again.
import { ApiError, isPublicEntryMaintenance } from "./errors";

const BUSY_RETRY_ATTEMPTS = 3;
const BUSY_RETRY_BUDGET_MS = 60_000;
const RATE_SPREAD_MS = 24_000;

export type BusyWait = {
  kind: "busy";
  seconds: number;
  retry: number;
  attempts: number;
};

export function withJitter(
  delayMs: number,
  maxExtraMs = Infinity,
  retries = 0,
  rate = false,
  polling = false,
): number {
  const spread = rate ? RATE_SPREAD_MS : Math.min(delayMs / 4, 500);
  const extra = Math.min(spread * 2 ** (polling ? 0 : retries), maxExtraMs);
  return delayMs + Math.floor(Math.random() * extra);
}

export function wait(
  delayMs: number,
  signal?: AbortSignal,
  deadline?: number,
): Promise<void> {
  signal?.throwIfAborted();
  return new Promise((resolve, reject) => {
    let timer = setTimeout(ready, delayMs);
    function ready() {
      if (deadline && typeof document !== "undefined" && document.hidden) {
        document.addEventListener("visibilitychange", visible);
        timer = setTimeout(finish, Math.ceil(deadline - performance.now()));
      } else finish();
    }
    function visible() {
      if (document.hidden) return;
      document.removeEventListener("visibilitychange", visible);
      clearTimeout(timer);
      // Tabs waking together need independent delays again.
      const left = (deadline ?? Infinity) - performance.now();
      timer = setTimeout(ready, Math.random() * Math.min(500, left));
    }
    function finish() {
      clearTimeout(timer);
      if (typeof document !== "undefined")
        document.removeEventListener("visibilitychange", visible);
      signal?.removeEventListener("abort", finish);
      if (signal?.aborted) reject(new DOMException("Aborted", "AbortError"));
      else resolve();
    }
    signal?.addEventListener("abort", finish, { once: true });
  });
}

/** Manual retries honor the full hint. */
export function manualRetryUntil(error: unknown): number | null {
  if (!(error instanceof ApiError)) return null;
  if (error.status !== 429 && !isPublicEntryMaintenance(error)) return null;
  const seconds = error.retryAfterSeconds;
  return seconds === undefined ? null : Date.now() + seconds * 1000;
}

/** Seconds to wait after a `busy` reply that didn’t count, else null. */
export function busyRetryAfter(error: unknown): number | null {
  if (
    !(error instanceof ApiError) ||
    error.status !== 429 ||
    error.code !== "busy" ||
    error.charged
  )
    return null;
  return Math.max(error.retryAfterSeconds ?? 2, 1);
}

function rateRetryAfter(error: unknown, polling: boolean) {
  return !polling &&
    error instanceof ApiError &&
    error.status === 429 &&
    error.code === "rate_limited" &&
    !error.charged
    ? (error.retryAfterSeconds ?? 2)
    : null;
}

type RetryRules = {
  getRetryAfter?: (error: unknown) => number | null;
  polling?: boolean;
};

/** Milliseconds until the next try, or null if there is none. */
function retryDelay(
  error: unknown,
  retries: number,
  attempts: number,
  deadline: number,
  { getRetryAfter = busyRetryAfter, polling = false }: RetryRules,
): number | null {
  const rate = rateRetryAfter(error, polling);
  const hint = rate ?? getRetryAfter(error);
  if (hint === null || retries >= attempts) return null;
  const baseMs = hint * 1000;
  const slackMs = deadline - performance.now() - baseMs;
  if (slackMs <= 0) return null;
  // Leave room for timer delivery when the server's hint barely fits.
  return withJitter(baseMs, slackMs / 2, retries, rate !== null, polling);
}

/** The caller that waits for a reply. */
export type Waiting<Wait> = {
  /** Whether it still wants the reply. */
  isCurrent: () => boolean;
  /** Learns what it waits for, and with null that this is over. */
  onWait?: (wait: Wait | null) => void;
  signal?: AbortSignal;
};

/**
 * Send, then retry refusals at most `attempts` times within one budget.
 * Polling keeps its own delays. Return null if ownership ends during a wait.
 */
export async function retryWhileBusy<T>(
  send: () => Promise<T>,
  {
    isCurrent,
    onWait = () => undefined,
    signal,
    attempts = BUSY_RETRY_ATTEMPTS,
    budgetMs = BUSY_RETRY_BUDGET_MS,
    ...rules
  }: Waiting<BusyWait> & RetryRules & { attempts?: number; budgetMs?: number },
): Promise<T | null> {
  const deadline = performance.now() + budgetMs;
  for (let retries = 0; ; retries++) {
    try {
      return await send();
    } catch (error) {
      const delayMs = retryDelay(error, retries, attempts, deadline, rules);
      if (delayMs === null || !isCurrent()) throw error;
      onWait({
        kind: "busy",
        seconds: Math.round(delayMs / 1000),
        retry: retries + 1,
        attempts,
      });
      await wait(delayMs, signal, deadline);
      onWait(null);
      if (!isCurrent()) return null;
      if (performance.now() >= deadline) throw error;
    }
  }
}

export function recoveryDelay(error: unknown, fallback: number) {
  return error instanceof ApiError
    ? error.retryAfterSeconds || fallback
    : fallback;
}
