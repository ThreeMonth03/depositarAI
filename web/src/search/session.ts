import { useEffect, useEffectEvent, useRef, useState } from "react";

import type { ReportInteraction, Session, TraceStatus } from "../api/endpoints";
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
  openSession,
  overviewSources,
  sendTurn,
} from "../api/turn";
import limits from "../generated/limits";
import type { PublicTurnReply as Reply } from "../generated/public-types";
import type { LocalizedText } from "../locale";
import { localize } from "../locale";
import { useAccess } from "./access";
import type {
  Attempt,
  AttemptOptions,
  NewAttempt,
  RetryQuery,
} from "./attempt";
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
import { rememberForReload, resumeSearch, takeReloadToken } from "./reload";
import { withShownChanges } from "./summary";
import { useTrace } from "./trace";
import { canReplay } from "./verification";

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
type Draft = { text: string; agent?: string };

function timeIn(milliseconds: number) {
  return Date.now() + milliseconds;
}

function isPast(time: number) {
  return Date.now() >= time;
}

export function useSearchSession(showHelp: boolean, boxText: () => string) {
  const [messages, setMessages] = useState<SearchMessage[]>([]);
  const [isRunning, setRunning] = useState(false);
  const [versions, setVersions] = useState<number[]>([]);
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
    draft?: Draft;
    sent: boolean;
  } | null>(null);
  const stoppedDraft = useRef<Draft | null>(null);
  const [canRestart, setCanRestart] = useState(false);
  const resetting = useRef(false);
  const expiresAt = useRef(Infinity);
  const timezone =
    Intl.DateTimeFormat().resolvedOptions().timeZone || "Asia/Taipei";

  useEffect(
    () => () => {
      pendingTurn.current?.controller.abort();
      generation.current++;
      activeExport.current = null;
      session.current = null;
    },
    [],
  );

  function keepStopped(stopped: Draft | null) {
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
    agent,
    hasConversation: messages.length > 0,
    onReady: resume,
    endSearch(error) {
      clearSession();
      setMustReset(false);
      setNotice(error ? { message: error, tone: "error" } : null);
    },
    fillBox(query, toAgent) {
      keepText({ text: query, agent: toAgent });
    },
    resend(replay) {
      void submit(replay.query, { replay });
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
    expiresAt.current = Infinity;
    check.end();
    setDraft("");
    setMessages([]);
    setVersions([]);
    rememberForReload(null, 0);
    setClock("");
    setRetryQuery(null);
    maintenanceDraft.current = null;
    setEpoch((e) => e + 1);
  }

  function resume(signal: AbortSignal) {
    const token = takeReloadToken();
    if (!token) return;
    busy.current = true;
    setRunning(true);
    void resumeSearch(token, signal)
      .then(({ session: opened, searches, started }) => {
        if (signal.aborted) return;
        session.current = opened;
        expiresAt.current = started + opened.expires_in * 1000;
        setHasSession(true);
        recording.restore(opened.trace);
        setVersions(searches.map(({ version }) => version));
        setMessages(
          searches.map((savedSearch) => ({
            id: String(++nextMessageId.current),
            role: "assistant",
            text: "",
            savedSearch,
            searchVersion: savedSearch.version,
          })),
        );
        setNotice({ message: (m) => m.resumedSearch, tone: "info" });
        checkTurnLimit(opened);
      })
      .catch(() => {
        if (!signal.aborted) setError((m) => m.earlierSearchUnavailable);
      })
      .finally(() => {
        busy.current = false;
        setRunning(false);
      });
  }

  useEffect(() => {
    const save = () => {
      const available = versions.length > 0 && !mustReset && !trace.isBlocked;
      rememberForReload(available ? session.current : null, expiresAt.current);
    };
    window.addEventListener("pagehide", save);
    return () => {
      window.removeEventListener("pagehide", save);
    };
  }, [versions, mustReset, trace.isBlocked]);

  function isBusy() {
    return busy.current || recording.isBusy() || resetting.current;
  }

  async function reset() {
    if (isBusy()) return;
    resetting.current = true;
    check.forgetQuestion();
    recording.begin();
    setResetting(true);
    const current = session.current;
    const ownerGeneration = generation.current;
    const stillCurrent = () =>
      generation.current === ownerGeneration && session.current === current;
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
        if (current.trace?.shared_search_id) {
          clearedTrace = decodeResetReply(response, current.trace);
          if (clearedTrace.enabled) throw new Error("trace_not_stopped");
        }
      }
      if (!stillCurrent()) return;
      const retained = stoppedDraft.current;
      clearSession(clearedTrace);
      if (retained) keepText(retained);
      if (access.status === "verify") access.recheck();
      setNotice(null);
      setMustReset(false);
    } catch (err) {
      if (!stillCurrent()) return;
      if (isPublicEntryMaintenance(err)) {
        setNotice({ message: maintenanceMessage(err), tone: "info" });
        return;
      }
      setError((m) => m.resetUnconfirmed);
      if (current?.trace?.shared_search_id) recording.blockAfterReset();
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
    const retained = pending.draft ?? { text: currentDraft, agent };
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
      isBusy() ||
      trace.isBlocked ||
      mustReset ||
      access.verification?.phase === "leaving" ||
      access.status !== "ready"
    );
  }

  async function submit(
    query: LocalizedText,
    options: AttemptOptions = { agent },
  ) {
    const text = localize(query);
    const message = newAttempt(text, messages, options);
    if (endIfDue(message.edit ? undefined : message)) return undefined;
    if (!canSubmit(text, !!(message.edit || message.searchAnyway)))
      return undefined;
    // An edit sends its ID or values. Its label stays in the transcript.
    if (!message.edit && queryTooLong(text)) {
      setRetryQuery(null);
      setError((m) => m.queryLength(MAX_QUERY_LENGTH));
      return undefined;
    }
    const attempt = beginAttempt(query, message);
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
    // Opening a session can take the question past its replay deadline.
    if (attempt.replay && !canReplay(attempt.replay)) {
      setMessages((prev) => prev.filter(({ id }) => id !== attempt.id));
      keepText(attempt);
      return;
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
    if (!boxText()) setAgent(agentOf(message.agent));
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
      draft: edit ? undefined : { text, agent: message.agent },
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
  }

  // The timer must see questions held for verification after the session opened.
  const onExpiry = useEffectEvent(expireSession);
  useEffect(() => {
    // The page can refuse a new session before this effect runs.
    if (!hasSession || expiresAt.current === Infinity) return undefined;
    const timer = setTimeout(onExpiry, expiresAt.current - Date.now());
    return () => {
      clearTimeout(timer);
    };
  }, [hasSession]);

  /** A background tab or a sleeping computer can hold the timer back. */
  function endIfDue(question?: Draft) {
    if (!isPast(expiresAt.current)) return false;
    // One more click sends the question as a new search.
    if (question)
      stoppedDraft.current ??= { text: question.text, agent: question.agent };
    expireSession();
    return true;
  }

  /** The new page has an empty box. What was typed goes before what was sent. */
  function keepText(sent?: Draft) {
    const typed = boxText();
    if (typed) setDraft(typed);
    else if (sent) {
      setDraft(sent.text);
      setAgent(agentOf(sent.agent));
    }
    return typed || sent?.text;
  }

  function expireSession() {
    const held = maintenanceDraft.current;
    const verification = access.verification;
    const question = verification?.query
      ? { text: verification.query, agent: verification.agent }
      : undefined;
    const sent =
      held ?? stoppedDraft.current ?? pendingTurn.current?.draft ?? question;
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
      setVersions([]);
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
    setVersions(reply.search_versions ?? []);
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
        searchVersion: reply.result.search ? reply.version : undefined,
        expandedResults: edit?.op === "repeat" && reply.result.status === "ok",
        requestedTopK: attempt.topK,
        conditionEditor: reply.condition_editor,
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
    forgetUnavailable(attempt, err);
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

  function forgetUnavailable(attempt: Attempt, err: unknown) {
    if (
      err instanceof ApiError &&
      err.code === "earlier_search_unavailable" &&
      attempt.edit?.op === "restore"
    ) {
      const missing = attempt.edit.version;
      setVersions((prev) => prev.filter((version) => version !== missing));
    }
  }

  function offerRecovery(
    attempt: Attempt,
    err: unknown,
    recovery: "reset" | "retry",
  ) {
    const { text, agent: toAgent, edit } = attempt;
    const isReset = recovery === "reset";
    const refused = isRefusedAsWritten(err);
    if (!edit && (isReset || isPublicEntryMaintenance(err) || refused)) {
      if (isReset) keepStopped({ text, agent: toAgent });
      else if (!refused) maintenanceDraft.current = heldDraft(attempt);
      keepText(attempt);
    }
    if (isReset) setMustReset(true);
    else if (!refused) setRetryQuery(retryOf(attempt));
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
    versions,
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
      if (session.current && !resetting.current) {
        setVersions([]);
        rememberForReload(null, 0);
        void recording.withdraw(session.current);
      }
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
    retry: () => retryQuery && submit(retryQuery.text, { retry: retryQuery }),
    reset,
    submit,
    searchAnyway: (query: string, token: string) =>
      submit(query, { searchAnyway: token }),
    agent,
    setAgent,
    searchInstead: (query: string) => submit(query, { agent: "search" }),
    editConditions: (edit: ConditionEdit, label: LocalizedText) =>
      submit(label, { edit, agent }),
  };
}
