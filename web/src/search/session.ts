import {
  useEffect,
  useEffectEvent,
  useLayoutEffect,
  useRef,
  useState,
} from "react";

import type { Session, TraceStatus } from "../api/endpoints";
import {
  ApiError,
  classifySearchError,
  isPublicEntryMaintenance,
  isSessionChanged,
  isVerificationRequired,
  maintenanceMessage,
  withReference,
} from "../api/errors";
import { request } from "../api/http";
import type { ConditionEdit, TurnReconciliation } from "../api/turn";
import {
  decodeReply,
  decodeResetReply,
  manualRetryUntil,
  openSession,
  sendTurn,
} from "../api/turn";
import limits from "../generated/limits";
import type { LocalizedText } from "../locale";
import { localize } from "../locale";
import { useAccess } from "./access";
import type { Turn } from "./activity";
import { useActivity } from "./activity";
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
import { useConversation } from "./conversation";
import { questionTexts } from "./question-texts";
import {
  readReload,
  rememberForReload,
  resumeSearch,
  searchEnded,
} from "./reload";
import { useStoppedReply } from "./stopped";
import { canReplay } from "./verification";

export const MAX_QUERY_LENGTH = limits.questionCharacters;

export function queryTooLong(text: string): boolean {
  // Match the BFF's code point limits before and after NFKC and space folding.
  if (Array.from(text).length > MAX_QUERY_LENGTH) return true;
  const normalized = text
    .normalize("NFKC")
    // Python str.split() treats these four separators as whitespace.
    // eslint-disable-next-line no-control-regex
    .replace(/[\p{White_Space}\u001c-\u001f]+/gu, " ")
    .replace(/^ | $/g, "");
  return Array.from(normalized).length > MAX_QUERY_LENGTH;
}

type Draft = { text: string; agent?: string };
type Retry = {
  query: RetryQuery;
  until: number | null;
  afterExpiry?: RetryQuery;
};

type Notice = {
  message: LocalizedText;
  tone: "error" | "info";
} & (
  | { retry?: Retry; reset?: never; resume?: never }
  | {
      reset: { restart?: Draft; lookup?: Attempt };
      retry?: never;
      resume?: boolean;
    }
);

function reloadFailed(): Notice {
  return {
    message: (m) => m.reloadUnavailable,
    tone: "error",
    reset: {},
    resume: true,
  };
}

function recoveryFor(attempt: Attempt, err: unknown): Retry | undefined {
  if (isRefusedAsWritten(err)) return undefined;
  return {
    query: retryOf(attempt),
    afterExpiry:
      isPublicEntryMaintenance(err) && !attempt.edit
        ? heldDraft(attempt)
        : undefined,
    until: manualRetryUntil(err),
  };
}

async function deleteSession(current: Session, signal: AbortSignal) {
  const response = await request<unknown>(
    "/api/session",
    undefined,
    current.token,
    "DELETE",
    10_000,
    signal,
  );
  if (!current.trace?.shared_search_id) return null;
  const cleared = decodeResetReply(response, current.trace);
  if (cleared.enabled) throw new Error("trace_not_stopped");
  return cleared;
}

export function useSearchSession(showHelp: boolean, boxText: () => string) {
  const history = useConversation();
  const { messages, versions, clock, opened, epoch } = history.conversation;
  const { trace, recording, changeMessages } = history;
  const [feedback, setNotice] = useState<Notice | null>(null);
  const [reload, setReload] = useState(() => readReload());
  const hidden = useRef(false);
  const [draft, setDraft] = useState<{ text: string } | null>(null);
  const [alternate, setAlternate] = useState<
    (Draft & { isDraft: boolean }) | null
  >(null);
  const [agent, setAgent] = useState<string>();
  const work = useActivity();
  const { activity } = work;

  function setError(message: LocalizedText) {
    setNotice({ message, tone: "error" });
  }

  // useAccess and clearSession call each other, because another identity ends
  // the search, and the end of a search ends the check that would send it.
  const { access, check } = useAccess({
    showHelp,
    boxText,
    draftForCheck: (query) => {
      const { alternate: previous, box } = questionTexts(
        { text: boxText(), agent },
        alternate,
        { text: query },
      );
      return previous ? box.text : undefined;
    },
    agent,
    hasConversation: messages.length > 0,
    onReady: () => {
      if (reload) void resume(reload);
    },
    endSearch(error, returning) {
      const saved = returning && hidden.current ? readReload(true) : undefined;
      hidden.current = false;
      const sent = pendingQuestion() ?? restart;
      work.cancel();
      clearSession(null, saved);
      keepText(sent);
      if (error) setError(error);
    },
    fillBox(query, toAgent, followUp) {
      keepText({ text: query, agent: toAgent }, followUp);
    },
    resend(replay) {
      void submit(replay.query, { replay });
    },
  });
  const notice =
    reload && access.status === "unavailable" ? reloadFailed() : feedback;
  const requiredReset = notice?.reset;
  const mustReset = !!requiredReset;
  const restart = requiredReset?.restart;
  const stopped = useStoppedReply(
    requiredReset?.lookup,
    () => history.current()?.session,
    recording.generation,
    endIfDue,
    applyStopped,
    (message) => {
      if (requiredReset)
        setNotice({ message, tone: "error", reset: requiredReset });
    },
  );

  function clearSession(
    traceStatus: TraceStatus | null = null,
    saved?: typeof reload,
  ) {
    history.clear(traceStatus);
    check.end();
    setDraft(null);
    rememberForReload(saved);
    setReload(saved);
    setNotice(null);
  }

  function endReload() {
    work.cancel();
    clearSession();
    if (opened) keepText();
    setError((m) => m.earlierSearchUnavailable);
  }

  async function resume(handle: NonNullable<typeof reload>) {
    if (isBusy()) return;
    if (handle.expiresAt <= Date.now()) {
      endReload();
      return;
    }
    const operation = {
      kind: "resume" as const,
      controller: new AbortController(),
    };
    work.begin(operation);
    setNotice(null);
    try {
      const saved = await resumeSearch(handle, operation.controller.signal);
      if (!work.owns(operation)) return;
      if (!saved || saved.expiresAt <= Date.now()) {
        endReload();
        return;
      }
      history.restore(saved);
      rememberForReload();
      setReload(undefined);
      setNotice({
        message: (m) => (opened ? m.searchUpdated : m.resumedSearch),
        tone: "info",
      });
      checkTurnLimit(saved.session);
    } catch (err) {
      if (!work.owns(operation)) return;
      if (searchEnded(err) || handle.expiresAt <= Date.now()) endReload();
      else setNotice(reloadFailed());
    } finally {
      work.finish(operation);
    }
  }

  const expireReload = useEffectEvent(endReload);
  useEffect(() => {
    if (!reload) {
      // A resume can finish after the page goes hidden. Its layout effect
      // already saved the fresh handle for a possible discard.
      if (!document.hidden) rememberForReload();
      return undefined;
    }
    const timer = setTimeout(() => {
      expireReload();
    }, reload.expiresAt - Date.now());
    return () => {
      clearTimeout(timer);
    };
  }, [reload]);

  function canSave() {
    // A turn can advance the version, but the same token reads its history.
    const operation = work.current();
    return (
      versions.length > 0 &&
      !mustReset &&
      !trace.isBlocked &&
      (!operation || operation.kind === "turn")
    );
  }

  const save = useEffectEvent((leaving: boolean) => {
    if (reload) {
      // A hidden page must not consume the handle while another page reads it.
      if (leaving && work.current()?.kind === "resume") work.cancel();
      rememberForReload(reload);
      return;
    }
    rememberForReload(
      canSave() && opened
        ? { token: opened.session.token, expiresAt: opened.expiresAt }
        : undefined,
    );
  });
  // A reply can arrive after the screen locks, before the browser discards
  // the tab. Recheck eligibility when the turn settles or the search ends.
  useLayoutEffect(() => {
    if (document.hidden && !hidden.current) save(false);
  }, [activity, opened, versions, mustReset, trace.isBlocked, reload]);

  useEffect(() => {
    const onVisibility = () => {
      // A page in the back-forward cache still needs its handle on pageshow.
      if (hidden.current) return;
      if (document.hidden) save(false);
      else if (!reload) rememberForReload();
    };
    const onHide = (event: PageTransitionEvent) => {
      hidden.current = event.persisted;
      save(true);
    };
    document.addEventListener("visibilitychange", onVisibility);
    window.addEventListener("pagehide", onHide);
    return () => {
      document.removeEventListener("visibilitychange", onVisibility);
      window.removeEventListener("pagehide", onHide);
    };
  }, [reload]);

  function isBusy() {
    return !!work.current() || recording.isBusy();
  }

  function finishReset(clearedTrace: TraceStatus | null) {
    clearSession(clearedTrace);
    if (restart || reload) keepText(restart);
    else setAlternate(null);
    if (access.status === "verify") access.recheck();
  }

  async function reset() {
    if (isBusy()) return;
    const operation = {
      kind: "reset" as const,
      controller: new AbortController(),
    };
    work.begin(operation);
    check.forgetQuestion();
    recording.begin();
    const current = reload ? undefined : history.current()?.session;
    try {
      const clearedTrace = current
        ? await deleteSession(current, operation.controller.signal)
        : null;
      if (!work.owns(operation)) return;
      finishReset(clearedTrace);
    } catch (err) {
      if (!work.owns(operation)) return;
      resetFailed(err, current);
    } finally {
      work.finish(operation);
    }
  }

  function resetFailed(err: unknown, current?: Session) {
    const maintenance = isPublicEntryMaintenance(err);
    const message: LocalizedText = maintenance
      ? maintenanceMessage(err)
      : (m) => m.resetUnconfirmed;
    const tone = maintenance ? "info" : "error";
    setNotice(
      requiredReset
        ? { message, tone, reset: requiredReset }
        : { message, tone },
    );
    if (!maintenance && current?.trace?.shared_search_id)
      recording.blockAfterReset();
  }

  function checkTurnLimit(current: Session) {
    if (current.version >= current.max_turns) {
      setNotice({ message: (m) => m.turnLimit, tone: "error", reset: {} });
    }
  }

  function stopWaiting() {
    const pending = work.current();
    if (!pending || pending.kind === "reset") return;
    const active = work.owns(pending);
    work.cancel();
    if (!active) return;
    if (pending.kind === "resume") {
      clearSession();
      if (opened) keepText();
      setNotice({ tone: "info", message: (m) => m.stoppedUnsent });
      return;
    }
    const { attempt } = pending;
    const retained = attempt.edit
      ? { text: boxText(), agent }
      : { text: attempt.text, agent: attempt.agent };
    keepText(attempt.edit ? undefined : retained);
    if (attempt.id)
      changeMessages((prev) =>
        prev.map((message) =>
          message.id === attempt.id ? { ...message, stopped: true } : message,
        ),
      );
    // A disconnected turn can still commit against this session.
    setNotice(
      attempt.submission
        ? {
            tone: "info",
            message: (m) => m.stoppedSent,
            reset: { restart: retained, lookup: attempt },
          }
        : { tone: "info", message: (m) => m.stoppedUnsent },
    );
  }

  const isResetting = activity?.operation.kind === "reset";
  const isRunning = !!activity && !isResetting;
  const disabled = !canSearch();

  function canSearch() {
    return (
      !activity &&
      !reload &&
      !trace.isBlocked &&
      !mustReset &&
      access.verification?.phase !== "leaving" &&
      access.status === "ready"
    );
  }

  function canSend(message: NewAttempt) {
    if (endIfDue(message.edit ? undefined : message)) return false;
    return !!history.current() || !(message.edit || message.searchAnyway);
  }

  async function submit(
    query: LocalizedText,
    options: AttemptOptions = { agent },
    onReject?: (message: LocalizedText) => boolean,
  ): Promise<false | undefined> {
    const text = localize(query);
    if (isBusy() || disabled || !text) return undefined;
    const message = newAttempt(text, messages, options);
    if (!canSend(message)) return undefined;
    // An edit sends its ID or values. Its label stays in the transcript.
    if (!message.edit && queryTooLong(text)) {
      setError((m) => m.queryLength(MAX_QUERY_LENGTH));
      return undefined;
    }

    const turn = beginAttempt(query, message);
    try {
      await deliver(turn);
    } catch (err) {
      if (isCurrent(turn)) return applyFailure(turn.attempt, err, onReject);
    } finally {
      work.finish(turn);
    }
    return undefined;
  }

  /** The session can end during each await, so check it before each step. */
  async function deliver(turn: Turn) {
    const { attempt, controller } = turn;
    let current = attempt.session;
    if (!current) {
      current = await openSession(trace.isChosen, controller.signal);
      if (!isCurrent(turn)) return;
      attempt.session = current;
      const refusal = history.start(current);
      if (refusal) setNotice({ message: refusal, tone: "info" });
    }
    // Opening a session can take the question past its replay deadline.
    if (attempt.replay && !canReplay(attempt.replay)) {
      changeMessages((prev) => prev.filter(({ id }) => id !== attempt.id));
      keepText(attempt);
      return;
    }
    const sent = await sendAttempt(turn, current);
    if (sent === null || !isCurrent(turn)) return;
    applySent(attempt, current, sent);
  }

  /** Show the message, and note what makes this attempt the newest one. */
  function beginAttempt(query: LocalizedText, message: NewAttempt): Turn {
    setNotice(null);
    prepareBox(message);
    check.dismiss();
    const attempt: Attempt = {
      ...message,
      id: history.ask(query, message),
      // A newer attempt invalidates status responses from an earlier turn.
      traceGeneration: recording.begin(),
      session: history.current()?.session ?? null,
    };
    const turn: Turn = {
      kind: "turn",
      controller: new AbortController(),
      attempt,
    };
    work.begin(turn);
    return turn;
  }

  function isCurrent(turn: Turn) {
    return work.owns(turn) && !endIfDue();
  }

  function prepareBox(message: NewAttempt) {
    if (message.edit) return;
    const typed = boxText() || message.replay?.followUp || "";
    const next = questionTexts(
      { text: typed, agent },
      alternate,
      message,
      true,
    );
    setAlternate(next.alternate);
    setDraft(next.box ? { text: next.box.text } : null);
    setAgent(agentOf(next.box ? next.box.agent : message.agent));
  }

  /** A background tab or a sleeping computer can hold the timer back. */
  function endIfDue(question?: Draft) {
    if (!history.expired()) return false;
    expireSession(question);
    return true;
  }

  /** A session change remounts the box. Keep both texts if they differ. */
  function keepText(sent?: Draft, followUp?: string) {
    const typed = boxText() || followUp || "";
    if (!sent) {
      setDraft(typed ? { text: typed } : null);
      return typed;
    }
    const next = questionTexts({ text: typed, agent }, alternate, sent);
    const box = next.box ?? sent;
    setDraft({ text: box.text });
    setAlternate(next.alternate);
    setAgent(agentOf(box.agent));
    return box.text;
  }

  function swap(next = alternate) {
    const text = boxText();
    if (!next || next.text === text) return text;
    if (text) setAlternate({ text, agent, isDraft: !next.isDraft });
    else if (next === alternate || !alternate?.isDraft) setAlternate(null);
    setAgent(agentOf(next.agent));
    return next.text;
  }

  function pendingQuestion() {
    const pending = work.current();
    if (pending?.kind === "turn" && !pending.attempt.edit)
      return pending.attempt;
    const verification = access.verification;
    if (verification?.query)
      return { text: verification.query, agent: verification.agent };
    return undefined;
  }

  function expireSession(newQuestion?: Draft) {
    const held = notice?.retry?.afterExpiry;
    const retained = held ?? restart ?? newQuestion ?? pendingQuestion();
    work.expire();
    clearSession();
    const text = keepText(retained);
    if (held) {
      setNotice({
        message: notice.message,
        tone: notice.tone,
        retry: { query: held, until: notice.retry?.until ?? null },
      });
      return;
    }
    if (text) {
      setNotice({ message: (m) => m.previousSearchExpired, tone: "info" });
      return;
    }
    setNotice({ tone: "error", message: (m) => m.sessionExpired, reset: {} });
  }

  const onExpiry = useEffectEvent(() => {
    endIfDue();
  });
  useEffect(() => {
    if (!opened || reload) return undefined;
    const timer = setTimeout(() => {
      onExpiry();
    }, opened.expiresAt - Date.now());
    return () => {
      clearTimeout(timer);
    };
  }, [opened, reload]);

  function sendAttempt(turn: Turn, current: Session) {
    const { attempt, controller } = turn;
    const timezone =
      Intl.DateTimeFormat().resolvedOptions().timeZone || "Asia/Taipei";
    attempt.submission = newSubmission(attempt, current.version, timezone);
    return sendTurn(
      attempt.submission,
      current.token,
      () => isCurrent(turn),
      (waiting) => {
        work.wait(turn, waiting);
      },
      attempt.recoveryAttempts,
      attempt.replay ? 0 : undefined,
      controller.signal,
      // The public entry counts what a guest sends, unless the site is busy.
      access.info?.mode === "private",
    );
  }

  function applyStopped(
    attempt: Attempt,
    current: Session,
    sent: TurnReconciliation,
  ) {
    if ("uncommitted" in sent) {
      recording.update(current, sent.trace, attempt.traceGeneration);
      setNotice({ message: (m) => m.stoppedFailed, tone: "info" });
      return;
    }
    applySent(attempt, current, sent);
    if (current.version < current.max_turns) setNotice(null);
    if (attempt.id)
      changeMessages((prev) =>
        prev.map((message) =>
          message.id === attempt.id ? { ...message, stopped: false } : message,
        ),
      );
  }

  function applySent(
    attempt: Attempt,
    current: Session,
    sent: TurnReconciliation,
  ) {
    // Without a reply, the visitor gets the question back.
    if (!("reply" in sent) && !attempt.edit) keepText(attempt);
    if ("uncommitted" in sent) {
      recording.update(current, sent.trace, attempt.traceGeneration);
      setNotice({
        message: withReference((m) => m.turnUnavailable, sent.requestId),
        tone: "error",
        retry: { query: retryOf(attempt, sent.recoveryAttempt), until: null },
      });
      return;
    }
    if ("committedVersion" in sent)
      history.missing(current, sent.committedVersion);
    else
      history.applyReply(
        attempt,
        current,
        decodeReply(sent.reply, current),
        sent.summaryOnRequest,
      );
    checkTurnLimit(current);
  }

  /** Return false to keep the editor open for verification or correction. */
  function applyFailure(
    attempt: Attempt,
    err: unknown,
    onReject?: (message: LocalizedText) => boolean,
  ): false | undefined {
    const current = attempt.session;
    if (current)
      recording.update(current, traceOf(err), attempt.traceGeneration);
    if (isVerificationRequired(err) && access.info?.mode === "anonymous") {
      holdForVerification(attempt);
      return false;
    }
    forgetUnavailable(attempt, err);
    if (offerRefresh(attempt, err)) return undefined;
    const { recovery, message } = classifySearchError(
      err,
      access.info,
      messages.some((item) => item.result?.search?.cards.length),
    );
    const action = offerRecovery(attempt, err, recovery);
    if (err instanceof ApiError && onReject?.(message)) {
      // A stale condition ID still requires a new search.
      if (recovery === "reset")
        setNotice({ message, tone: "error", ...action });
      return false;
    }
    showFailure(attempt, err, message, action);
    return undefined;
  }

  function showFailure(
    attempt: Attempt,
    err: unknown,
    message: LocalizedText,
    action: ReturnType<typeof offerRecovery>,
  ) {
    const declined = !attempt.session && isRecordingDeclined(err);
    if (declined) trace.setChosen(false);
    setNotice({
      ...action,
      message: declined
        ? (m) => `${localize(message, m)} ${m.traceDidNotStart}`
        : message,
      tone: isPublicEntryMaintenance(err) ? "info" : "error",
    });
  }

  function offerRefresh(attempt: Attempt, err: unknown) {
    if (!isSessionChanged(err)) return false;
    if (!opened || !versions.length || trace.isBlocked) return false;
    if (!attempt.edit) keepText(attempt);
    const handle = {
      token: opened.session.token,
      expiresAt: opened.expiresAt,
    };
    rememberForReload(handle);
    setReload(handle);
    setNotice({
      message: (m) => m.searchChanged,
      tone: "error",
      reset: {},
      resume: true,
    });
    return true;
  }

  function forgetUnavailable(attempt: Attempt, err: unknown) {
    if (
      err instanceof ApiError &&
      err.code === "earlier_search_unavailable" &&
      attempt.edit?.op === "restore"
    ) {
      history.forgetVersion(attempt.edit.version);
    }
  }

  function offerRecovery(
    attempt: Attempt,
    err: unknown,
    recovery: "reset" | "retry",
  ) {
    const { text, agent: toAgent, edit } = attempt;
    if (
      !edit &&
      (boxText() ||
        recovery === "reset" ||
        isPublicEntryMaintenance(err) ||
        isRefusedAsWritten(err))
    )
      keepText(attempt);
    if (err instanceof ApiError && err.status === 410) access.recheck();
    if (recovery === "reset")
      return {
        reset: { restart: edit ? undefined : { text, agent: toAgent } },
      };
    return { retry: recoveryFor(attempt, err) };
  }

  function holdForVerification(attempt: Attempt) {
    const { id, text, edit, retry, replay, agent: toAgent } = attempt;
    const interrupted = messages.length > (retry ? 1 : 0);
    if (!interrupted) {
      changeMessages((prev) =>
        prev.filter((message) =>
          retry ? message.role !== "user" : message.id !== id,
        ),
      );
    }
    if (!edit && (!interrupted || boxText())) keepText(attempt);
    check.require({
      interrupted,
      condition: !!edit,
      allowAutomatic: !replay,
      query: edit ? undefined : text,
      agent: toAgent,
    });
  }

  return {
    messages,
    versions,
    retryOverview: history.retryOverview,
    canExportSnapshot: history.canExportSnapshot,
    disabled,
    isRunning,
    drafting: work.drafting,
    alternate,
    swap,
    editQuestion: (text: string) => swap({ text, agent, isDraft: false }),
    stopWaiting,
    waiting: activity?.waiting ?? null,
    isResetting,
    trace,
    hasSession: opened !== null,
    withdrawTrace: () => {
      const current = history.current();
      if (current && work.current()?.kind !== "reset") {
        rememberForReload();
        history.withdraw(current.session);
      }
    },
    notice,
    checkingReply: stopped.checking,
    checkReply: stopped.check,
    mustReset,
    clock,
    epoch,
    access,
    draft,
    retry: () => {
      if (reload && !isBusy() && access.status !== "checking") {
        setNotice(null);
        access.recheck();
        return;
      }
      const query = notice?.retry?.query;
      if (query && (notice.retry?.until ?? 0) <= Date.now())
        void submit(query.text, { retry: query });
    },
    reset,
    submit,
    searchAnyway: (query: string, token: string) =>
      submit(query, { searchAnyway: token }),
    agent,
    setAgent,
    searchInstead: (query: string) => submit(query, { agent: "search" }),
    editConditions: (
      edit: ConditionEdit,
      label: LocalizedText,
      onReject?: (message: LocalizedText) => boolean,
    ) => submit(label, { edit, agent }, onReject),
  };
}
