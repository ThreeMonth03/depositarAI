import { useEffect, useRef, useState } from "react";

import type { CaptureStatus, Session, TraceStatus } from "../api/endpoints";
import { ApiError } from "../api/errors";
import { request } from "../api/http";
import {
  decodeResetReply,
  decodeTraceReply,
  retryWhileBusy,
} from "../api/turn";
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

function disconnected(error: unknown) {
  return (
    error instanceof TypeError ||
    (error instanceof DOMException && error.name === "TimeoutError")
  );
}

async function deleteSession(current: Target, signal: AbortSignal) {
  const response = await retryWhileBusy(
    () =>
      request<unknown>(
        "/api/session",
        undefined,
        current.token,
        "DELETE",
        10_000,
        signal,
      ),
    () => !signal.aborted && Date.now() < current.expiresAt,
    Infinity,
    undefined,
    current.expiresAt - Date.now(),
    (error) =>
      error instanceof ApiError &&
      error.status === 429 &&
      error.code === "session_busy"
        ? Math.max(1, error.retryAfterSeconds ?? 2)
        : null,
    signal,
  );
  signal.throwIfAborted();
  const trace = current.session?.trace;
  if (!trace?.shared_search_id) return null;
  const cleared = decodeResetReply(response, trace);
  if (cleared.enabled) throw new Error("trace_not_stopped");
  return cleared;
}

/** Each retired search has its own deadline and at most one online retry. */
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
    const owns = () => generation === recording.generation();
    let shared: Session | undefined;
    let warned = false;
    let timer: ReturnType<typeof setTimeout>;

    function finish(last?: TraceStatus | null) {
      if (signal.aborted) return;
      controller.abort();
      if (shared) recording.endDeletion(shared, last ?? undefined);
      if (warned) setWarnings((count) => count - 1);
    }

    function expire() {
      finish();
    }

    signal.addEventListener(
      "abort",
      () => {
        clearTimeout(timer);
        active.delete(controller);
      },
      { once: true },
    );

    function warn() {
      if (warned || signal.aborted) return;
      warned = true;
      setWarnings((count) => count + 1);
    }

    function failed(target: Target, error: unknown, retry: boolean) {
      if (signal.aborted) return;
      if (searchEnded(error)) {
        finish();
        return;
      }
      warn();
      if (shared) recording.blockAfterReset(shared);
      if (!retry && disconnected(error)) {
        window.addEventListener(
          "online",
          () => {
            void remove(target, true);
          },
          { once: true, signal },
        );
      }
    }

    async function remove(target: Target, retry = false) {
      if (Date.now() >= target.expiresAt) {
        finish();
        return;
      }
      try {
        signal.throwIfAborted();
        const last = await deleteSession(target, signal);
        finish(last);
      } catch (error) {
        failed(target, error, retry);
      }
    }

    async function openedTarget(
      requested: Opening,
    ): Promise<Target | undefined> {
      try {
        const session = await requested;
        return { token: session.token, expiresAt: session.expiresAt, session };
      } catch (error) {
        if (!disconnected(error) || signal.aborted) finish();
        else {
          timer = setTimeout(expire, limits.searchMinutes * 60_000);
          warn();
        }
        return undefined;
      }
    }

    async function retire() {
      const target = opening ? await openedTarget(opening) : saved;
      if (!target || signal.aborted) return;
      timer = setTimeout(expire, target.expiresAt - Date.now());
      if (owns() && target.session?.trace?.shared_search_id) {
        shared = target.session;
        recording.retainForWithdrawal(shared);
      }
      if (withdrawal) await withdrawal;
      await remove(target);
    }
    void retire();
  }

  return { start, warning: warnings > 0 };
}

/** Withdrawing a shared search deletes what the site saved of it. The status
 * on the page can still be about the search before this one.
 */
export function keepsLists(
  opened: { session: Session } | null,
  isWithdrawing: boolean,
) {
  const deletion = opened?.session.trace?.deletion_status ?? "none";
  return !isWithdrawing && deletion === "none";
}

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

  function clear(last: TraceStatus | null) {
    begin();
    setChosen(false);
    retiring.current = undefined;
    setClosing(undefined);
    setStatus(last);
    setError("");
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

  async function withdraw(current: Session) {
    if (!current.trace?.shared_search_id || busy.current) return;
    // A late turn response must not restore a choice the user has withdrawn.
    const started = begin();
    const owns = () =>
      generation.current === started &&
      (isOpen(current) || closing === current);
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
      if (!owns()) return;
      if (response.enabled) throw new Error("trace_not_stopped");
      retiring.current = undefined;
      setClosing(undefined);
      current.trace = response;
      setStatus(response);
      setChosen(false);
      if (response.deletion_status === "pending")
        poll(current, generation.current);
    } catch {
      if (!owns()) return;
      setError("traceWithdrawalUnconfirmed");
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
      update,
      confirm,
      restore: (saved: TraceStatus | undefined) => {
        setStatus(saved ?? null);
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
        retiring.current = undefined;
        setClosing(undefined);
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
