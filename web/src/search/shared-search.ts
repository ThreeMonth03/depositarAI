import { useEffect, useRef, useState } from "react";

import { recoveryDelay, retryWhileBusy } from "../api/busy-retry";
import { decodeResetReply, decodeTraceReply } from "../api/decode-replies";
import type { CaptureStatus, Session, TraceStatus } from "../api/endpoints";
import { ApiError } from "../api/errors";
import { request } from "../api/http";
import limits from "../generated/limits";
import type { LocalizedText } from "../locale";
import { searchEnded } from "./resume-after-reload";

const refusals: Partial<Record<CaptureStatus, LocalizedText>> = {
  network_limit: (m) => m.traceVisitorLimit,
  session_limit: (m) => m.traceNotStarted,
  unavailable: (m) => m.traceNotStarted,
};

type Target = { token: string; expiresAt: number; session?: Session };
type Opening = Promise<Session & { expiresAt: number }>;

const RETRY_MAX_SECONDS = 60;

/** Only the site can say that a search is deleted. Until it does, ask again
 * at growing intervals, but never after the search has ended.
 */
function deleteSession(
  { token, expiresAt, session }: Target,
  signal: AbortSignal,
  unconfirmed: () => void,
) {
  const trace = session?.trace;
  let seconds = 1;
  return retryWhileBusy(
    async () => {
      const response = await request<unknown>(
        "/api/session",
        undefined,
        token,
        "DELETE",
        10_000,
        signal,
      );
      if (!trace?.shared_search_id) return null;
      const cleared = decodeResetReply(response, trace);
      if (cleared.enabled) throw new Error("trace_not_stopped");
      return cleared;
    },
    {
      isCurrent: () => !signal.aborted && Date.now() < expiresAt,
      signal,
      attempts: Infinity,
      budgetMs: expiresAt - Date.now(),
      getRetryAfter(error) {
        if (searchEnded(error)) return null;
        // A question that still runs only delays the deletion.
        if (!(error instanceof ApiError && error.code === "session_busy"))
          unconfirmed();
        seconds = Math.min(seconds * 2, RETRY_MAX_SECONDS);
        return Math.max(recoveryDelay(error, seconds), seconds);
      },
      polling: true,
    },
  );
}

/** Each search that a new one replaces is deleted in the background. */
export function useDeletion() {
  const pending = useRef(new Set<AbortController>());
  const [warnings, setWarnings] = useState(0);

  useEffect(() => {
    const active = pending.current;
    return () => {
      for (const controller of active) controller.abort();
    };
  }, []);

  function start(
    saved: Target | undefined,
    opening: Opening | undefined,
    withdrawal: Promise<unknown> | undefined,
    recording: ReturnType<typeof useSharedSearch>["recording"],
  ) {
    if (!saved && !opening) return;
    const controller = new AbortController();
    const { signal } = controller;
    const active = pending.current;
    active.add(controller);
    const generation = recording.generation();
    let shared: Session | undefined;
    let warned = false;
    let timer: ReturnType<typeof setTimeout>;

    signal.addEventListener(
      "abort",
      () => {
        clearTimeout(timer);
        active.delete(controller);
      },
      { once: true },
    );

    function finish(last?: TraceStatus | null) {
      if (signal.aborted) return;
      controller.abort();
      if (shared) recording.endDeletion(shared, last ?? undefined);
      if (warned) setWarnings((count) => count - 1);
    }

    function endAt(expiresAt: number) {
      timer = setTimeout(() => {
        finish();
      }, expiresAt - Date.now());
    }

    function unconfirmed() {
      if (warned || signal.aborted) return;
      warned = true;
      setWarnings((count) => count + 1);
      if (shared) recording.blockAfterReset(shared);
    }

    async function openedTarget(
      requested: Opening,
    ): Promise<Target | undefined> {
      try {
        const session = await requested;
        return { token: session.token, expiresAt: session.expiresAt, session };
      } catch (error) {
        // Without a refusal that the page can read, a search may be open.
        if (error instanceof ApiError) finish();
        else {
          unconfirmed();
          endAt(Date.now() + limits.searchMinutes * 60_000);
        }
        return undefined;
      }
    }

    function keepRecord({ session }: Target) {
      if (generation !== recording.generation()) return;
      if (!session?.trace?.shared_search_id) return;
      shared = session;
      recording.retainForWithdrawal(session);
    }

    async function retire() {
      const target = opening ? await openedTarget(opening) : saved;
      if (!target || signal.aborted) return;
      endAt(target.expiresAt);
      keepRecord(target);
      if (withdrawal) await withdrawal;
      try {
        finish(await deleteSession(target, signal, unconfirmed));
      } catch (error) {
        if (searchEnded(error)) finish();
      }
    }
    void retire();
  }

  return { start, warning: warnings > 0 };
}

/** The version whose count can still open its datasets. Withdrawing a shared
 * search deletes what the site saved of it. The status on the page can still
 * be about the search before this one.
 */
export function openCountVersion(
  opened: { session: Session } | null,
  isWithdrawing: boolean,
) {
  const deletion = opened?.session.trace?.deletion_status ?? "none";
  if (isWithdrawing || deletion !== "none") return undefined;
  return opened?.session.version;
}

/** Whether the page still holds the key of the search that this record is of. */
export function isOwnRecord(
  closing: Session | undefined,
  opened: { session: Session } | null,
  record: TraceStatus | null,
) {
  const own = (closing ?? opened?.session)?.trace?.shared_search_id;
  return !!own && own === record?.shared_search_id;
}

/** The next question starts a new search if this one is gone. So only the
 * other error holds it up.
 */
const unconfirmed = (failure: unknown) =>
  searchEnded(failure) ? "traceResetUnconfirmed" : "traceWithdrawalUnconfirmed";

/** A shared search: the visitor's choice, and what became of it. */
export function useSharedSearch(isOpen: (session: Session) => boolean) {
  const [isChosen, setChosen] = useState(false);
  const [status, setStatus] = useState<TraceStatus | null>(null);
  const [closing, setClosing] = useState<Session>();
  const retiring = useRef<Session | undefined>(undefined);
  const [error, setError] = useState<
    "" | "traceResetUnconfirmed" | "traceWithdrawalUnconfirmed"
  >("");
  const [isWithdrawing, setWithdrawing] = useState(false);
  // An explicit withdrawal must settle before the visitor sends another turn.
  const isBlocked = isWithdrawing || error === "traceWithdrawalUnconfirmed";
  const busy = useRef<Promise<unknown> | undefined>(undefined);
  // A newer turn or choice makes the earlier answers about the record too old.
  const generation = useRef(0);

  /** Start a turn or a reset. What was asked before it no longer counts. */
  function begin() {
    return ++generation.current;
  }

  function clear() {
    begin();
    setChosen(false);
    busy.current = undefined;
    setWithdrawing(false);
    if (retiring.current) {
      // Its number and the button stay until the deletion settles or that
      // search has ended. It doesn't stop the visitor from searching.
      setError((last) => last && "traceResetUnconfirmed");
      return;
    }
    setStatus(null);
    setError("");
  }

  /** Nothing is left to do about the record of an earlier search. */
  function release() {
    retiring.current = undefined;
    setClosing(undefined);
    busy.current = undefined;
    setWithdrawing(false);
  }

  function poll(current: Session, turn: number) {
    const identifier = current.trace?.shared_search_id;
    if (!identifier) return;
    const isCurrent = () =>
      generation.current === turn &&
      isOpen(current) &&
      current.trace?.shared_search_id === identifier;
    void (async () => {
      for (const delay of [100, 500, 1500]) {
        await new Promise((resolve) => setTimeout(resolve, delay));
        if (!isCurrent()) return;
        let next: TraceStatus;
        try {
          next = decodeTraceReply(
            await request<unknown>(
              "/api/session",
              undefined,
              current.token,
              "GET",
              10_000,
            ),
          );
        } catch {
          // Status checks never alter search state or recovery actions.
          return;
        }
        if (!isCurrent() || next.shared_search_id !== identifier) return;
        current.trace = next;
        setStatus(next);
        if (
          next.capture_status !== "queued" &&
          next.deletion_status !== "pending"
        )
          return;
      }
    })();
  }

  function update(
    current: Session,
    next: TraceStatus | undefined,
    turn: number,
  ) {
    if (!next || turn !== generation.current || closing) return;
    current.trace = next;
    setStatus(next);
    if (next.capture_status === "queued") poll(current, turn);
  }

  /** Compare a new session with the choice. Return why nothing is recorded. */
  function confirm(opened: TraceStatus | undefined, capture: boolean) {
    if (!closing) setStatus(opened ?? null);
    const isRecording = !!opened?.enabled;
    if (isRecording === capture) {
      setChosen(isRecording);
      return undefined;
    }
    if (isRecording) throw new Error("unexpected_capture");
    const refusal = opened && refusals[opened.capture_status];
    if (!refusal) throw new Error("capture_not_confirmed");
    setChosen(false);
    return refusal;
  }

  /** Return whether the site no longer has this search. */
  async function withdraw(current: Session) {
    if (!current.trace?.shared_search_id || busy.current) return false;
    // A late turn response must not restore a choice the user has withdrawn.
    const started = begin();
    const owns = () =>
      generation.current === started &&
      (isOpen(current) || retiring.current === current);
    setWithdrawing(true);
    setError("");
    try {
      busy.current = request<unknown>(
        "/api/session",
        { capture: false },
        current.token,
        "PATCH",
        10_000,
      );
      const response = decodeTraceReply(await busy.current);
      if (!owns()) return false;
      if (response.enabled) throw new Error("trace_not_stopped");
      release();
      current.trace = response;
      setStatus(response);
      setChosen(false);
      if (response.deletion_status === "pending")
        poll(current, generation.current);
      return false;
    } catch (failure) {
      if (!owns()) return false;
      setError(unconfirmed(failure));
      return searchEnded(failure);
    } finally {
      if (owns()) {
        busy.current = undefined;
        setWithdrawing(false);
      }
    }
  }

  return {
    // What the page shows, and the visitor's choice.
    trace: { isChosen, setChosen, status, error, isWithdrawing, isBlocked },
    // What a search and a reset do to the record.
    recording: {
      begin,
      generation: () => generation.current,
      clear,
      // Somebody else may use the page now.
      forgetDeletion: release,
      update,
      confirm,
      restore: (saved: TraceStatus | undefined) => {
        if (!closing) setStatus(saved ?? null);
        setChosen(!!saved?.enabled);
      },
      withdraw,
      isBusy: () => !!busy.current,
      withdrawal: () => busy.current?.catch(() => {}),
      closing,
      retainForWithdrawal: (current: Session) => {
        retiring.current = current;
        setClosing(current);
        setStatus(current.trace ?? null);
        setError("");
      },
      blockAfterReset: (current: Session) => {
        if (retiring.current === current) setError("traceResetUnconfirmed");
      },
      endDeletion: (current: Session, last?: TraceStatus) => {
        if (retiring.current !== current) return;
        release();
        setError("");
        if (last) setStatus(last);
        else if (current.trace)
          setStatus({
            ...current.trace,
            enabled: false,
            deletion_status: "unavailable",
          });
      },
    },
  };
}
