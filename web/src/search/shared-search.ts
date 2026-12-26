import { useRef, useState } from "react";

import type { CaptureStatus, Session, TraceStatus } from "../api/endpoints";
import { request } from "../api/http";
import { decodeTraceReply } from "../api/turn";
import type { LocalizedText } from "../locale";

const refusals: Partial<Record<CaptureStatus, LocalizedText>> = {
  network_limit: (m) => m.traceVisitorLimit,
  session_limit: (m) => m.traceNotStarted,
  unavailable: (m) => m.traceNotStarted,
};

/** A shared search: the visitor's choice, and what became of it. */
export function useSharedSearch(isOpen: (session: Session) => boolean) {
  const [isChosen, setChosen] = useState(false);
  const [status, setStatus] = useState<TraceStatus | null>(null);
  const [error, setError] = useState<
    "" | "traceResetUnconfirmed" | "traceWithdrawalUnconfirmed"
  >("");
  const [isWithdrawing, setWithdrawing] = useState(false);
  // No search starts while a record may exist that the visitor doesn't want.
  const isBlocked = isWithdrawing || !!error;
  const busy = useRef(false);
  // A newer turn or choice makes the earlier answers about the record too old.
  const generation = useRef(0);

  /** Start a turn or a reset. What was asked before it no longer counts. */
  function begin() {
    return ++generation.current;
  }

  function clear(last: TraceStatus | null) {
    begin();
    setChosen(false);
    setStatus(last);
    setError("");
    busy.current = false;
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
    if (!next || turn !== generation.current) return;
    current.trace = next;
    setStatus(next);
    if (next.capture_status === "queued") poll(current, turn);
  }

  /** Compare a new session with the choice. Return why nothing is recorded. */
  function confirm(opened: TraceStatus | undefined, capture: boolean) {
    setStatus(opened ?? null);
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
    begin();
    busy.current = true;
    setWithdrawing(true);
    setError("");
    try {
      const response = decodeTraceReply(
        await request<unknown>(
          "/api/session",
          { capture: false },
          current.token,
          "PATCH",
          10_000,
        ),
      );
      if (!isOpen(current)) return;
      if (response.enabled) throw new Error("trace_not_stopped");
      current.trace = response;
      setStatus(response);
      setChosen(false);
      if (response.deletion_status === "pending")
        poll(current, generation.current);
    } catch {
      if (!isOpen(current)) return;
      setError("traceWithdrawalUnconfirmed");
    } finally {
      if (isOpen(current)) {
        busy.current = false;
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
      isBusy: () => busy.current,
      // The website didn't confirm that it deleted the record.
      blockAfterReset: () => {
        setError("traceResetUnconfirmed");
      },
    },
  };
}
