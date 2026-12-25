import { useEffect, useRef, useState } from "react";

import type {
  CaptureStatus,
  ReportInteraction,
  Session,
  TraceStatus,
} from "../api/endpoints";
import { reportInteraction } from "../api/endpoints";
import {
  ApiError,
  classifySearchError,
  isPublicEntryMaintenance,
  isVerificationRequired,
  maintenanceMessage,
} from "../api/errors";
import { request } from "../api/http";
import type { ConditionEdit, TurnReconciliation, TurnWait } from "../api/turn";
import {
  busyRetryAfter,
  decodeReply,
  decodeResetReply,
  decodeTraceReply,
  openSession,
  overviewSources,
  sendTurn,
} from "../api/turn";
import limits from "../generated/limits";
import type { PublicTurnReply as Reply } from "../generated/public-types";
import type { LocalizedText } from "../locale";
import { localize } from "../locale";
import { useAccess } from "./access";
import type { Attempt, NewAttempt, RetryQuery } from "./attempt";
import {
  agentOf,
  heldDraft,
  isRecordingDeclined,
  isRefusedAsWritten,
  newAttempt,
  newSubmission,
  retryOf,
  traceOf,
} from "./attempt";
import type { ResultExportSnapshot } from "./export";
import { createResultExport } from "./export";
import type { SearchMessage } from "./messages";
import { useOverviews } from "./overview";
import { withShownChanges } from "./summary";

export const MAX_QUERY_LENGTH = limits.questionCharacters;

export function queryTooLong(text: string): boolean {
  // Match the BFF's code point limits before and after NFKC and space folding.
  if ([...text].length > MAX_QUERY_LENGTH) return true;
  const normalized = text
    .normalize("NFKC")
    // Python str.split() treats these four separators as whitespace.
    // eslint-disable-next-line no-control-regex
    .replace(/[\p{White_Space}\u001c-\u001f]+/gu, " ")
    .replace(/^ | $/g, "");
  return [...normalized].length > MAX_QUERY_LENGTH;
}

type SearchNotice = { message: LocalizedText; tone: "error" | "info" };
type StoppedDraft = { text: string };

function timeIn(milliseconds: number) {
  return Date.now() + milliseconds;
}

function isPast(time: number) {
  return Date.now() >= time;
}

const refusals: Partial<Record<CaptureStatus, LocalizedText>> = {
  visitor_limit: (m) => m.traceVisitorLimit,
  session_limit: (m) => m.traceNotStarted,
  unavailable: (m) => m.traceNotStarted,
};

/** The record of a test search: the visitor's choice, and what became of it. */
function useTrace(isOpen: (session: Session) => boolean) {
  const [isChosen, setChosen] = useState(false);
  const [status, setStatus] = useState<TraceStatus | null>(null);
  const [error, setError] = useState<
    "" | "traceResetUnconfirmed" | "traceWithdrawalUnconfirmed"
  >("");
  const [isWithdrawing, setWithdrawing] = useState(false);
  // No search starts while a record may exist that the visitor doesn't want.
  const [isBlocked, setBlocked] = useState(false);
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
    setBlocked(false);
  }

  function poll(current: Session, turn: number) {
    const identifier = current.trace?.test_session_id;
    if (!identifier) return;
    const isCurrent = () =>
      generation.current === turn &&
      isOpen(current) &&
      current.trace?.test_session_id === identifier;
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
        if (!isCurrent() || next.test_session_id !== identifier) return;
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
  function confirm(opened: TraceStatus | undefined) {
    setStatus(opened ?? null);
    const isRecording = !!opened?.enabled;
    if (isRecording === isChosen) return undefined;
    if (isRecording) throw new Error("unexpected_capture");
    const refusal = opened && refusals[opened.capture_status];
    if (!refusal) throw new Error("capture_not_confirmed");
    setChosen(false);
    return refusal;
  }

  async function withdraw(current: Session) {
    if (!current.trace?.test_session_id || busy.current) return;
    // A late turn response must not restore a choice the user has withdrawn.
    begin();
    busy.current = true;
    setWithdrawing(true);
    setBlocked(true);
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
      setBlocked(false);
      if (response.deletion_status === "pending")
        poll(current, generation.current);
    } catch {
      if (!isOpen(current)) return;
      setError("traceWithdrawalUnconfirmed");
    } finally {
      busy.current = false;
      setWithdrawing(false);
    }
  }

  return {
    // What the page shows, and the visitor's choice.
    trace: { isChosen, setChosen, status, error, isWithdrawing, isBlocked },
    // What a search and a reset do to the record.
    recording: {
      begin,
      clear,
      update,
      confirm,
      withdraw,
      isBusy: () => busy.current,
      // The website didn't confirm that it deleted the record.
      blockAfterReset: () => {
        setError("traceResetUnconfirmed");
        setBlocked(true);
      },
    },
  };
}

export function useSearchSession(showHelp: boolean, boxText: () => string) {
  const [messages, setMessages] = useState<SearchMessage[]>([]);
  const [isRunning, setRunning] = useState(false);
  const [waiting, setWaiting] = useState<TurnWait | null>(null);
  const [notice, setNotice] = useState<SearchNotice | null>(null);
  const [mustReset, setMustReset] = useState(false);
  const [clock, setClock] = useState("");
  const [epoch, setEpoch] = useState(0);
  const [hasSession, setHasSession] = useState(false);
  const [isResetting, setResetting] = useState(false);
  const [draft, setDraft] = useState<string | null>(null);
  const [agent, setAgent] = useState<string>();
  const [retryQuery, setRetryQuery] = useState<RetryQuery | null>(null);
  const maintenanceDraft = useRef<RetryQuery | null>(null);
  // When a busy refusal suggests sending the failed search again.
  const [retryAt, setRetryAt] = useState<number | null>(null);
  const session = useRef<Session | null>(null);
  const activeExport = useRef<ResultExportSnapshot | null>(null);
  // These IDs are component-local React keys, not authentication tokens.
  const nextMessageId = useRef(0);
  const generation = useRef(0);
  const busy = useRef(false);
  const pendingTurn = useRef<{
    controller: AbortController;
    id: string | null;
    draft?: StoppedDraft;
    sent: boolean;
  } | null>(null);
  const stoppedDraft = useRef<StoppedDraft | null>(null);
  const [canRestart, setCanRestart] = useState(false);
  const resetting = useRef(false);
  const expiry = useRef<ReturnType<typeof setTimeout> | null>(null);
  const expiresAt = useRef(Infinity);
  const timezone =
    Intl.DateTimeFormat().resolvedOptions().timeZone || "Asia/Taipei";

  useEffect(
    () => () => {
      if (expiry.current) clearTimeout(expiry.current);
      pendingTurn.current?.controller.abort();
      generation.current++;
      activeExport.current = null;
      session.current = null;
    },
    [],
  );

  function keepStopped(stopped: StoppedDraft | null) {
    stoppedDraft.current = stopped;
    setCanRestart(stopped !== null);
  }

  function setError(message: LocalizedText) {
    setNotice({ message, tone: "error" });
  }

  const { trace, recording } = useTrace(isOpen);
  const overviews = useOverviews(isOpen, (id, overview) => {
    setMessages((prev) =>
      prev.map((message) =>
        message.id === id ? { ...message, overview } : message,
      ),
    );
  });

  /** A session that ended never comes back, and the next one is a new object. */
  function isOpen(opened: Session) {
    return session.current === opened;
  }

  // useAccess and clearSession call each other, because another identity ends
  // the search, and the end of a search ends the check that would send it.
  const { access, check } = useAccess({
    showHelp,
    boxText,
    hasConversation: messages.length > 0,
    endSearch(error) {
      clearSession();
      setMustReset(false);
      setNotice(error ? { message: error, tone: "error" } : null);
    },
    fillBox(query, toAgent) {
      setDraft(query);
      setAgent(agentOf(toAgent));
    },
    resend(query, toAgent) {
      void submit(query, undefined, undefined, true, { agent: toAgent });
    },
  });
  function clearSession(traceStatus: TraceStatus | null = null) {
    generation.current++;
    keepStopped(null);
    setHasSession(false);
    recording.clear(traceStatus);
    session.current = null;
    activeExport.current = null;
    overviews.forget();
    if (expiry.current) clearTimeout(expiry.current);
    expiry.current = null;
    expiresAt.current = Infinity;
    check.end();
    setDraft("");
    setMessages([]);
    setClock("");
    setRetryQuery(null);
    maintenanceDraft.current = null;
    setEpoch((e) => e + 1);
  }

  async function reset() {
    if (busy.current || recording.isBusy() || resetting.current) return;
    resetting.current = true;
    check.forgetQuestion();
    recording.begin();
    setResetting(true);
    const current = session.current;
    const ownerGeneration = generation.current;
    try {
      let clearedTrace: TraceStatus | null = null;
      if (current) {
        const response = await request<unknown>(
          "/api/session",
          undefined,
          current.token,
          "DELETE",
          10_000,
        );
        if (current.trace?.test_session_id) {
          clearedTrace = decodeResetReply(response, current.trace);
          if (clearedTrace.enabled) throw new Error("trace_not_stopped");
        }
      }
      if (generation.current !== ownerGeneration || session.current !== current)
        return;
      const retained = stoppedDraft.current;
      clearSession(clearedTrace);
      if (retained) keepText(retained);
      if (access.status === "verify") access.recheck();
      setNotice(null);
      setMustReset(false);
    } catch (err) {
      if (generation.current !== ownerGeneration || session.current !== current)
        return;
      if (isPublicEntryMaintenance(err)) {
        setNotice({ message: maintenanceMessage(err), tone: "info" });
        return;
      }
      setError((m) => m.resetUnconfirmed);
      if (current?.trace?.test_session_id) recording.blockAfterReset();
    } finally {
      resetting.current = false;
      setResetting(false);
    }
  }

  function checkTurnLimit(current: Session) {
    if (current.version >= current.max_turns) {
      setMustReset(true);
      setError((m) => m.turnLimit);
    }
  }

  function stopWaiting(currentDraft: string) {
    const pending = pendingTurn.current;
    if (!pending || pending.controller.signal.aborted) return;
    pending.controller.abort();
    const retained = pending.draft ?? { text: currentDraft };
    setDraft(retained.text);
    if (pending.id)
      setMessages((prev) =>
        prev.map((message) =>
          message.id === pending.id ? { ...message, stopped: true } : message,
        ),
      );
    if (pending.sent) {
      keepStopped(retained);
      // A disconnected turn can still commit against this session.
      setMustReset(true);
    }
    setNotice({
      tone: "info",
      message: pending.sent ? (m) => m.stoppedSent : (m) => m.stoppedUnsent,
    });
  }

  function canSubmit(text: string, needsSession: boolean) {
    return !(
      !text ||
      (needsSession && session.current === null) ||
      busy.current ||
      resetting.current ||
      recording.isBusy() ||
      trace.isBlocked ||
      mustReset ||
      access.verification?.phase === "leaving" ||
      access.status !== "ready"
    );
  }

  async function submit(
    query: LocalizedText,
    retry?: RetryQuery,
    edit = retry?.edit,
    replay = false,
    choice: { searchAnyway?: string; agent?: string } = { agent },
  ) {
    const text = localize(query);
    if (endIfDue(edit ? undefined : text)) return undefined;
    const needsSession = [edit, choice.searchAnyway].some(Boolean);
    if (!canSubmit(text, needsSession)) return undefined;
    if (queryTooLong(text)) {
      setRetryQuery(null);
      setError((m) => m.queryLength(MAX_QUERY_LENGTH));
      return undefined;
    }
    const attempt = beginAttempt(
      query,
      newAttempt(text, messages, { retry, edit, replay, ...choice }),
    );
    try {
      await deliver(attempt);
    } catch (err) {
      return applyFailure(attempt, err);
    } finally {
      pendingTurn.current = null;
      busy.current = false;
      setWaiting(null);
      setRunning(false);
    }
    return undefined;
  }

  /** The session can end during each await, so check it before each step. */
  async function deliver(attempt: Attempt) {
    let current = attempt.session;
    if (!current) {
      current = await openSession(trace.isChosen, attempt.signal);
      if (isStale(attempt)) return;
      startSession(attempt, current);
    }
    const sent = await sendAttempt(attempt, current);
    if (sent === null || isStale(attempt)) return;
    applySent(attempt, current, sent);
  }

  /** Show the message, and note what makes this attempt the newest one. */
  function beginAttempt(query: LocalizedText, message: NewAttempt): Attempt {
    const { text, edit, retry } = message;
    busy.current = true;
    setRunning(true);
    setNotice(null);
    setRetryQuery(null);
    setDraft(null);
    setAgent(agentOf(message.agent));
    maintenanceDraft.current = null;
    check.dismiss();
    const id =
      edit?.op === "repeat" || (retry && !retry.freshSession)
        ? null
        : String(++nextMessageId.current);
    const controller = new AbortController();
    pendingTurn.current = {
      controller,
      id,
      draft: edit ? undefined : { text },
      sent: false,
    };
    if (id) {
      setMessages((prev) => [
        ...prev,
        {
          id,
          role: "user",
          text,
          ...(typeof query === "function" && { localizedText: query }),
        },
      ]);
    }
    return {
      ...message,
      id,
      signal: controller.signal,
      generation: generation.current,
      // A newer attempt invalidates status responses from an earlier turn.
      traceGeneration: recording.begin(),
      session: session.current,
    };
  }

  function isStale(attempt: Attempt) {
    endIfDue();
    return (
      attempt.signal.aborted ||
      generation.current !== attempt.generation ||
      session.current !== attempt.session
    );
  }

  function startSession(attempt: Attempt, opened: Session) {
    attempt.session = opened;
    session.current = opened;
    setHasSession(true);
    const refusal = recording.confirm(opened.trace);
    if (refusal) setNotice({ message: refusal, tone: "info" });
    const lifetime = opened.expires_in * 1000;
    expiresAt.current = timeIn(lifetime);
    expiry.current = setTimeout(expireSession, lifetime);
  }

  /** A background tab or a sleeping computer can hold the timer back. */
  function endIfDue(question?: string) {
    if (!isPast(expiresAt.current)) return false;
    // One more click sends the question as a new search.
    if (question) stoppedDraft.current ??= { text: question };
    expireSession();
    return true;
  }

  /** The new page has an empty box. What was typed goes before what was sent. */
  function keepText(sent?: StoppedDraft) {
    const text = boxText() || sent?.text;
    if (text) setDraft(text);
    return text;
  }

  function expireSession() {
    const held = maintenanceDraft.current;
    const sent = held ?? stoppedDraft.current ?? pendingTurn.current?.draft;
    clearSession();
    const text = keepText(sent);
    if (held) {
      maintenanceDraft.current = held;
      setRetryQuery(held);
      return;
    }
    if (text) {
      setMustReset(false);
      setNotice({ message: (m) => m.previousSearchExpired, tone: "info" });
      return;
    }
    setMustReset(true);
    setError((m) => m.sessionExpired);
  }

  function sendAttempt(attempt: Attempt, current: Session) {
    attempt.submission = newSubmission(attempt, current.version, timezone);
    if (pendingTurn.current) pendingTurn.current.sent = true;
    return sendTurn(
      attempt.submission,
      current.token,
      () => !isStale(attempt),
      setWaiting,
      attempt.recoveryAttempts,
      attempt.replay ? 0 : undefined,
      attempt.signal,
      // The public entry counts what a guest sends, unless the site is busy.
      access.info?.mode === "private",
    );
  }

  function applySent(
    attempt: Attempt,
    current: Session,
    sent: TurnReconciliation,
  ) {
    // Without a reply, the visitor gets the question back.
    if (!("reply" in sent) && !attempt.edit) setDraft(attempt.text);
    if ("uncommitted" in sent) {
      recording.update(current, sent.trace, attempt.traceGeneration);
      setRetryQuery(retryOf(attempt, sent.recoveryAttempt));
      setRetryAt(null);
      setError((m) => m.turnUnavailable);
      return;
    }
    if ("committedVersion" in sent) {
      if (sent.committedVersion > current.max_turns)
        throw new Error("invalid_committed_version");
      current.version = sent.committedVersion;
      activeExport.current = null;
      const id = String(++nextMessageId.current);
      setMessages((prev) => [
        ...prev,
        {
          id,
          role: "assistant",
          text: "",
          localizedText: (m) => m.turnResultMissing,
        },
      ]);
    } else applyReply(attempt, current, decodeReply(sent.reply, current));
    checkTurnLimit(current);
  }

  function applyReply(attempt: Attempt, current: Session, reply: Reply) {
    const { edit } = attempt;
    const exportSnapshot = createResultExport(
      reply,
      attempt.submission?.top_k ?? attempt.topK,
      new Date().toISOString(),
    );
    activeExport.current = exportSnapshot;
    current.version = reply.version;
    recording.update(current, reply.trace, attempt.traceGeneration);
    setClock(reply.context_used.reference_date);
    const id = String(++nextMessageId.current);
    const cited =
      reply.result.status === "ok" ? overviewSources(reply.result.search) : 0;
    setMessages((prev) => [
      ...prev,
      {
        id,
        role: "assistant",
        text: reply.result.search ? "" : (reply.result.message.text ?? ""),
        result: withShownChanges(reply.result, prev, edit),
        reportInteraction: interactionReport(current, reply),
        expandedResults: edit?.op === "repeat" && reply.result.status === "ok",
        requestedTopK: attempt.topK,
        conditionTools: reply.condition_tools,
        exportSnapshot,
        ...(cited ? { overview: { state: "loading" as const } } : {}),
      },
    ]);
    if (cited) {
      overviews.request(id, {
        session: current,
        version: reply.version,
        cited,
      });
    }
  }

  function interactionReport(
    current: Session,
    { version, interaction }: Reply,
  ): ReportInteraction | undefined {
    if (!interaction) return undefined;
    return (action) =>
      isOpen(current)
        ? reportInteraction(action, current.token, version, interaction)
        : Promise.reject(new Error("interaction_session_ended"));
  }

  /** Say what went wrong. Return false when only the browser check is due. */
  function applyFailure(attempt: Attempt, err: unknown) {
    // Expiry invalidates failed replies as well as successful ones.
    if (isStale(attempt)) return undefined;
    const current = attempt.session;
    if (current)
      recording.update(current, traceOf(err), attempt.traceGeneration);
    if (isVerificationRequired(err) && access.info?.mode === "anonymous") {
      holdForVerification(attempt);
      return false;
    }
    const { recovery, message } = classifySearchError(err, access.info);
    offerRecovery(attempt, err, recovery);
    const declined = !current && isRecordingDeclined(err);
    if (declined) trace.setChosen(false);
    setNotice({
      message: declined
        ? (m) => `${localize(message, m)} ${m.traceDidNotStart}`
        : message,
      tone: isPublicEntryMaintenance(err) ? "info" : "error",
    });
    return undefined;
  }

  function offerRecovery(
    attempt: Attempt,
    err: unknown,
    recovery: "reset" | "retry",
  ) {
    const { text, edit } = attempt;
    const isReset = recovery === "reset";
    if (!edit && (isReset || isPublicEntryMaintenance(err))) {
      if (isReset) keepStopped({ text });
      else maintenanceDraft.current = heldDraft(attempt);
      setDraft(text);
    }
    if (isReset) setMustReset(true);
    else if (!isRefusedAsWritten(err)) setRetryQuery(retryOf(attempt));
    const wait = busyRetryAfter(err);
    setRetryAt(wait === null ? null : timeIn(wait * 1000));
    if (err instanceof ApiError && err.status === 410) access.recheck();
  }

  function holdForVerification(attempt: Attempt) {
    const { id, text, edit, retry, replay, agent: toAgent } = attempt;
    const conversation = messages.length > (retry ? 1 : 0);
    if (!conversation) {
      setMessages((prev) =>
        prev.filter((message) =>
          retry ? message.role !== "user" : message.id !== id,
        ),
      );
      if (!edit) setDraft(text);
    }
    check.require({
      interrupted: conversation,
      condition: !!edit,
      allowAutomatic: !replay,
      query: edit ? undefined : text,
      agent: toAgent,
    });
  }

  return {
    messages,
    retryOverview: overviews.retry,
    canExportSnapshot: (snapshot: ResultExportSnapshot) =>
      session.current !== null && activeExport.current === snapshot,
    isRunning,
    stopWaiting,
    canRestartStoppedTurn: canRestart,
    waiting,
    isResetting,
    trace,
    hasSession,
    withdrawTrace: () => {
      if (session.current && !resetting.current)
        void recording.withdraw(session.current);
    },
    notice,
    mustReset,
    clock,
    epoch,
    access,
    draft,
    canRetry: retryQuery !== null,
    retryText: retryQuery?.edit ? undefined : retryQuery?.text,
    retryAt: retryQuery !== null ? retryAt : null,
    retry: () => retryQuery && submit(retryQuery.text, retryQuery),
    reset,
    submit,
    searchAnyway: (query: string, token: string) =>
      submit(query, undefined, undefined, false, { searchAnyway: token }),
    agent,
    setAgent,
    searchInstead: (query: string) =>
      submit(query, undefined, undefined, false, { agent: "search" }),
    editConditions: (edit: ConditionEdit, label: LocalizedText) =>
      submit(label, undefined, edit),
  };
}
