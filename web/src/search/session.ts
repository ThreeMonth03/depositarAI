import { useEffect, useEffectEvent, useState } from "react";

import { decodeReply } from "../api/decode-replies";
import type { Session } from "../api/endpoints";
import {
  ApiError,
  classifySearchError,
  InvalidTurnResponse,
  isPublicEntryMaintenance,
  isSessionChanged,
  isVerificationRequired,
  messageWithWait,
  openingFailed,
  UnconfirmedTurn,
  withReference,
} from "../api/errors";
import type { TurnReconciliation } from "../api/turn";
import { openSession, sendTurn } from "../api/turn";
import type { Reject, SubmitEdit } from "../condition-editor";
import type { LocalizedText } from "../locale";
import { joinSentences, localize } from "../locale";
import { useRetryCountdown } from "../search-progress";
import { useAccess } from "./access";
import type { Attempt, AttemptOptions, NewAttempt } from "./attempt";
import {
  isRecordingDeclined,
  newAttempt,
  newSubmission,
  retryFor,
  returnsToBox,
  traceOf,
} from "./attempt";
import { useConversation } from "./conversation";
import { useDeadlineCheck, useSearchExpiry } from "./expiry";
import { useQuestionBox } from "./question-box";
import {
  isSameQuestion,
  MAX_QUERY_LENGTH,
  previousQuestion,
  queryTooLong,
  questionWithoutQuotes,
} from "./question-texts";
import { useReloadStorage } from "./reload-storage";
import {
  checkUntil,
  type Handle,
  readReload,
  type ResumedSearch,
  resumeSearch,
  searchEnded,
  withSearches,
} from "./resume-after-reload";
import type { Turn } from "./running-request";
import { useRunningRequest } from "./running-request";
import type { Pressed, Sending } from "./sending";
import {
  goesOutLater,
  isOnItsWay,
  lockReason,
  queuedQuestion,
  sendingState,
} from "./sending";
import type { Notice } from "./session-notices";
import {
  lookupMessage,
  reloadFailed,
  restoredNotice,
  turnLimit,
} from "./session-notices";
import { isOwnRecord, openCountVersion, useDeletion } from "./shared-search";
import { useStoppedReply } from "./stopped";
import { canReplay } from "./verification";

export function useSearchSession(
  showHelp: boolean,
  readBox: () => string | undefined,
) {
  const [pressed, setPressed] = useState<Pressed>();
  const [announced, setAnnounced] = useState(0);
  const sendWhenReady = queuedQuestion(pressed);
  const boxText = () => readBox() ?? "";
  const history = useConversation();
  const { messages, versions, clock, opened, epoch } = history.conversation;
  const { trace, recording, changeMessages } = history;
  const [feedback, setNotice] = useState<Notice | null>(null);
  const [filterUntil, setFilterUntil] = useState<number | null>(null);
  const filterWait = useRetryCountdown(filterUntil);
  const [reload, setReload] = useState(() => readReload());
  const box = useQuestionBox(readBox);
  const { alternate, agent } = box;
  const work = useRunningRequest();
  const { runningRequest, isRunning } = work;
  const deletion = useDeletion();

  function setError(message: LocalizedText) {
    setNotice({ message, tone: "error" });
  }

  // useAccess and clearSession call each other, because another identity ends
  // the search, and the end of a search ends the check that would send it.
  const { access, check } = useAccess({
    showHelp,
    boxText: readBox,
    box,
    sendWhenReady,
    hasConversation: messages.length > 0,
    onReady: () => {
      // A controlled textarea can revert a live change on the next render.
      if (sendWhenReady && readBox() !== sendWhenReady)
        box.showAgain(sendWhenReady);
      if (reload) void resume(reload);
    },
    endSearch(error, returning) {
      const saved = returning ? storage.returning() : undefined;
      work.cancel();
      recording.forgetDeletion();
      clearSession(!error, saved);
      if (error) setError(error);
    },
    resend(replay) {
      void submit(replay.query, { replay });
    },
  });
  const notice =
    reload && access.status === "unavailable" ? reloadFailed() : feedback;
  const requiredReset = notice?.reset;
  const mustReset = !!requiredReset;
  const stopped = useStoppedReply(
    requiredReset?.lookup,
    () => history.current()?.session,
    recording.generation,
    endIfDue,
    applyStopped,
    stoppedFailure,
  );

  const storage = useReloadStorage(
    reload,
    history,
    mustReset,
    work,
    !!requiredReset?.lookup,
  );

  /** Keep the search that has to load before another question. */
  function keepReload(handle?: Handle) {
    storage.saveHandle(handle);
    setReload(handle);
  }

  function clearSession(keepTexts = true, saved?: Handle) {
    deadline.cancel();
    stopped.cancel();
    setFilterUntil(null);
    history.clear();
    check.end();
    setPressed(undefined);
    keepReload(saved);
    setNotice(null);
    if (keepTexts) box.putBack();
    else box.forget();
  }

  function restore(saved: ResumedSearch) {
    history.restore(saved);
    if (saved.reply) box.answer();
    else box.putBack();
  }

  function endReload(cancelled = false) {
    work.cancel();
    clearSession();
    if (cancelled) setNotice({ tone: "info", message: (m) => m.stoppedUnsent });
    else
      setError((m) =>
        reload?.lookup ? m.replyUnknown : m.earlierSearchUnavailable,
      );
  }

  async function resume(handle: Handle, cancelled = false) {
    if (isBusy()) return;
    const operation = {
      kind: "resume" as const,
      controller: new AbortController(),
    };
    work.begin(operation, handle.lookup ? { kind: "recover" } : null);
    setNotice(null);
    try {
      const saved = await resumeSearch(handle, operation.controller.signal);
      if (!work.owns(operation)) return;
      if (!saved) {
        endReload(cancelled);
        return;
      }
      restore(saved);
      setReload(undefined);
      const outcome = restoredNotice(saved, !!opened, cancelled);
      setNotice(turnLimit(saved.session, outcome));
    } catch (err) {
      if (!work.owns(operation)) return;
      resumeFailed(err);
    } finally {
      work.finish(operation);
    }
  }

  function resumeFailed(err: unknown) {
    if (searchEnded(err)) endReload();
    else {
      const failure = reloadFailed();
      const reference =
        err instanceof InvalidTurnResponse || err instanceof ApiError
          ? err.requestId
          : undefined;
      setNotice({
        ...failure,
        message: withReference(failure.message, reference),
      });
    }
  }

  const expireReload = useEffectEvent(() => {
    if (work.current()?.kind !== "resume") endReload();
  });
  useEffect(() => {
    if (!reload) return undefined;
    // A clock jump cannot cancel the first read. Its own timeout bounds it.
    const remaining = checkUntil(reload.expiresAt) - Date.now();
    const timer = setTimeout(expireReload, Math.max(remaining, 10_000));
    return () => {
      clearTimeout(timer);
    };
  }, [reload]);

  function isBusy() {
    return !!work.current() || recording.isBusy();
  }

  /** Only a button that says so keeps the texts. */
  function reset(keepTexts = false) {
    const withdrawal = recording.withdrawal();
    const current = history.current();
    const target = current
      ? {
          token: current.session.token,
          expiresAt: current.expiresAt,
          session: current.session,
        }
      : reload;
    const opening = work.retire();
    clearSession(keepTexts);
    if (access.status === "verify") access.recheck();
    deletion.start(target, opening, withdrawal, recording);
  }

  function stopRecovery() {
    if (!reload) return;
    // Give up the answer, but keep the handle for the earlier searches.
    if (!reload.lookup) {
      setNotice({
        tone: "info",
        message: (m) => m.stoppedUnsent,
        reset: {},
        resume: true,
      });
      return;
    }
    const handle = { token: reload.token, expiresAt: reload.expiresAt };
    keepReload(handle);
    void resume(handle, true);
  }

  function stopWaiting() {
    const pending = work.current();
    if (!pending) return;
    work.cancel();
    if (pending.kind === "resume") {
      stopRecovery();
      return;
    }
    const { attempt } = pending;
    if (!attempt.edit) box.putBack();
    if (attempt.id) history.changeMessage(attempt.id, { stopped: true });
    // A disconnected turn can still commit against this session.
    setNotice(
      attempt.lookup
        ? {
            tone: "info",
            message: (m) => m.stoppedSent,
            reset: { lookup: attempt },
          }
        : { tone: "info", message: (m) => m.stoppedUnsent },
    );
  }

  const deadline = useDeadlineCheck(history, !!reload, {
    ended: expireSession,
    changed(saved) {
      work.cancel();
      restore(saved);
      storage.clear();
      setNotice(
        turnLimit(saved.session, {
          message: (m) => m.searchUpdated,
          tone: "info",
        }),
      );
    },
    failed(handle, err) {
      work.cancel();
      box.putBack();
      keepReload(handle);
      resumeFailed(err);
    },
  });

  const { sending, reason } = sendingState({
    isTurn: work.isTurn,
    isLoading: isRunning,
    isLookingUp: stopped.checking,
    isConfirming: deadline.isHolding,
    pressed,
    access,
    reload,
    reset: requiredReset,
    messages,
    trace,
  });

  const firstSteps: Partial<Record<Sending, () => void>> = {
    recheck: access.recheck,
    restart: () => {
      reset(true);
    },
    load: loadAgain,
    "look up": lookUp,
    withdraw: withdrawTrace,
  };

  /** The visitor sent a question that can't go out yet. The object is new each
   * time, so that the page shows the notice again. */
  function press(question: string) {
    firstSteps[sending]?.();
    // A question that waits for the check is sent after it.
    const { query, agent: asked } = access.verification ?? {};
    const waits =
      !!query &&
      isSameQuestion({ text: query, agent: asked }, { text: question, agent });
    setPressed({ question, goesOut: goesOutLater(sending) || waits });
    // Beside an answer, the notice gets the focus, and that reads it already.
    if (sending !== "choose") setAnnounced((count) => count + 1);
  }

  function loadAgain() {
    if (!reload || isBusy() || access.status === "checking") return;
    setNotice(null);
    access.recheck();
  }

  function lookUp() {
    if (!isBusy()) void stopped.check();
  }

  function withdrawTrace() {
    if (recording.closing) {
      if (trace.error) void recording.withdraw(recording.closing);
      return;
    }
    const current = history.current();
    if (!current) return;
    storage.clear();
    void history.withdraw(current.session).then((isOver) => {
      if (isOver)
        setNotice({
          message: (m) => m.sessionExpired,
          tone: "error",
          reset: {},
        });
    });
  }

  function canSend(message: NewAttempt) {
    // An edit sends its ID or values. Its label stays in the transcript.
    if (!message.edit && queryTooLong(message.text)) {
      setError((m) => m.queryLength(MAX_QUERY_LENGTH));
      return false;
    }

    return !!history.current() || !(message.edit || message.searchAnyway);
  }

  /** Another request can have begun since the last render. */
  function canSubmit() {
    return !isBusy() && sending === "now";
  }

  function submission(text: string, options: AttemptOptions) {
    if (!text || !canSubmit() || (options.edit && filterWait > 0)) return null;
    const message = newAttempt(text, messages, options, trace.isChosen);
    if (deadline.isHoldingQuestion()) {
      if (!message.edit) box.put(message);
      return null;
    }
    return canSend(message) ? message : null;
  }

  async function submit(
    query: LocalizedText,
    options: AttemptOptions & { fromBox?: boolean } = { agent, fromBox: true },
    onReject?: Reject,
  ): Promise<boolean> {
    const message = submission(localize(query), options);
    if (!message) return false;
    const delayed = history.expired();
    if (delayed && !(await confirmSearch(message))) return false;
    prepareBox(message, options.fromBox && !delayed);
    const turn = beginAttempt(query, message);
    try {
      return await deliver(turn);
    } catch (err) {
      if ((await deadlineHolds(turn)) && work.owns(turn))
        applyFailure(turn.attempt, err, onReject);
      return false;
    } finally {
      work.finish(turn);
    }
  }

  async function confirmSearch(message: NewAttempt) {
    // The box is empty by now. Show the question while the site answers.
    if (!message.edit) box.put(message);
    return (await deadline.check(true)) && canSubmit();
  }

  /** The session can end during each await, so check it before each step. */
  async function deliver(turn: Turn) {
    const { attempt, controller } = turn;
    let current = attempt.session;
    if (!current) {
      const opening = openSession(
        attempt.capture,
        controller.signal,
        (waiting) => {
          work.wait(turn, waiting);
        },
        attempt.replay ? 0 : undefined,
        () => work.owns(turn),
      );
      turn.opening = opening;
      const openedSession = await opening;
      delete turn.opening;
      current = openedSession;
      if (!work.owns(turn)) return false;
      attempt.session = current;
      const refusal = history.start(openedSession, attempt.capture);
      if (refusal) setNotice({ message: refusal, tone: "info" });
    }
    // Opening a session can take the question past its replay deadline.
    if (attempt.replay && !canReplay(attempt.replay)) {
      changeMessages((prev) => prev.filter(({ id }) => id !== attempt.id));
      box.putBack();
      return false;
    }
    const sent = await withSearches(
      await sendAttempt(turn, current),
      current.token,
      controller.signal,
    );
    // The search can also end while this check returns.
    if (!sent || !(await deadlineHolds(turn)) || !work.owns(turn)) return false;
    return applySent(attempt, current, sent);
  }

  /** Show the message, and note what makes this attempt the newest one. */
  function beginAttempt(query: LocalizedText, message: NewAttempt): Turn {
    setNotice(null);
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

  /** The POST and the deadline read can finish in either order. */
  async function deadlineHolds(turn: Turn) {
    return work.owns(turn) && (!history.expired() || (await deadline.check()));
  }

  function prepareBox(message: NewAttempt, isFromBox?: boolean) {
    const waiting = check.dismiss();
    if (message.edit) box.sendFilter();
    else box.send(message, isFromBox, message.replay?.followUp, waiting);
  }

  /** A background tab or a sleeping computer can hold the timer back. */
  function endIfDue() {
    if (!history.expired()) return false;
    void deadline.check();
    return true;
  }

  function expireSession() {
    const held = notice?.retry?.afterExpiry;
    // An answer that is still on its way has lost its search.
    work.cancel();
    clearSession();
    if (held) {
      const { message, tone, retry } = notice;
      const until = retry?.until ?? null;
      setNotice({ message, tone, retry: { query: held, until } });
      return;
    }
    // The page is empty again, so the box takes the next question at once.
    const kept = box.isFilled();
    setNotice({
      tone: "info",
      message: (m) =>
        kept ? m.previousSearchExpired : m.previousSearchExpiredEmpty,
    });
  }

  const expiring = useSearchExpiry(
    history,
    !!reload,
    sending === "now",
    expireSession,
    () => {
      void deadline.check();
    },
  );

  function sendAttempt(turn: Turn, current: Session) {
    const { attempt, controller } = turn;
    const { timeZone } = Intl.DateTimeFormat().resolvedOptions();
    // Without a time zone, the website takes that of its settings.
    const timezone =
      timeZone === "Etc/Unknown" ? undefined : timeZone || undefined;
    attempt.submission = newSubmission(attempt, current.version, timezone);
    const openedSession = history.current();
    if (!openedSession) return null;
    return sendTurn(
      attempt.submission,
      current.token,
      () => work.owns(turn),
      (waiting) => {
        work.wait(turn, waiting);
      },
      attempt.replay ? 0 : undefined,
      controller.signal,
      // The public entry counts what a guest sends, unless the site is busy.
      access.info?.mode === "private",
      (lookup) => {
        attempt.lookup = lookup;
        const { expiresAt } = openedSession;
        storage.saveHandle({ token: current.token, expiresAt, lookup });
      },
    );
  }

  function stoppedFailure(attempt: Attempt, error: unknown) {
    if (!requiredReset || offerRefresh(attempt, error)) return;
    const actions = isSessionChanged(error) ? {} : requiredReset;
    setNotice({
      message: messageWithWait(error),
      tone: "error",
      reset: actions,
    });
  }

  function applyStopped(
    attempt: Attempt,
    current: Session,
    sent: TurnReconciliation,
  ) {
    const failed = "uncommitted" in sent;
    if (failed && sent.uncommitted === "unknown") {
      recording.update(current, sent.trace, attempt.traceGeneration);
      setNotice({
        reset: { lookup: attempt },
        message: withReference(lookupMessage(sent), sent.requestId),
        tone: "info",
      });
      return;
    }
    applySent(attempt, current, sent);
    if (!failed && current.version < current.max_turns) setNotice(null);
    if (attempt.id) history.changeMessage(attempt.id, { stopped: false });
  }

  function applySent(
    attempt: Attempt,
    current: Session,
    sent: TurnReconciliation,
  ) {
    if (!attempt.edit) {
      if ("reply" in sent) box.answer();
      // Without a reply, the visitor gets the question back.
      else box.putBack();
    }
    if ("uncommitted" in sent) {
      recording.update(current, sent.trace, attempt.traceGeneration);
      const message = withReference(lookupMessage(sent), sent.requestId);
      setNotice({
        message,
        tone: "error",
        ...(sent.uncommitted === "unknown"
          ? { reset: { lookup: attempt } }
          : { retry: retryFor(messages, attempt, undefined, sent) }),
      });
      return false;
    }
    let applied = false;
    if ("committedVersion" in sent)
      history.missing(current, sent.committedVersion, sent.searches);
    else {
      const reply = decodeReply(sent.reply, current, sent.requestId);
      history.applyReply(
        { ...attempt, requestId: sent.turnId },
        current,
        reply,
        sent.summaryOnRequest,
      );
      applied = reply.result.status === "ok" && !!reply.result.search;
    }
    if (current.version >= current.max_turns) setNotice(turnLimit(current));
    return applied;
  }

  function applyFailure(attempt: Attempt, err: unknown, onReject?: Reject) {
    const current = attempt.session;
    if (current)
      recording.update(current, traceOf(err), attempt.traceGeneration);
    if (isVerificationRequired(err) && access.info?.mode === "anonymous") {
      holdForVerification(attempt);
      return;
    }
    forgetUnavailable(attempt, err);
    if (offerRefresh(attempt, err)) return;
    const { recovery, message } = explain(attempt, err);
    const action = offerRecovery(attempt, err, recovery);
    if (err instanceof ApiError && onReject?.(message, action.retry?.until)) {
      removeRefusedEdit(attempt, action, message);
      return;
    }
    showFailure(attempt, err, message, action);
  }

  function explain({ session }: Attempt, err: unknown) {
    if (!session) return openingFailed(err, access.info);
    const hasResults = messages.some(
      (item) => item.result?.search?.cards.length,
    );
    return classifySearchError(err, access.info, hasResults);
  }

  function removeRefusedEdit(
    attempt: Attempt,
    action: ReturnType<typeof offerRecovery>,
    message: LocalizedText,
  ) {
    if (action.retry?.until) setFilterUntil(action.retry.until);
    changeMessages((prev) => prev.filter(({ id }) => id !== attempt.id));
    // A stale condition ID still requires a new search.
    if (action.reset) setNotice({ message, tone: "error", ...action });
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
        ? (m) => joinSentences(localize(message, m), m.traceDidNotStart)
        : message,
      tone: isPublicEntryMaintenance(err) ? "info" : "error",
    });
  }

  function offerRefresh(attempt: Attempt, err: unknown) {
    if (!isSessionChanged(err)) return false;
    // The first question starts before React knows of its session.
    const current = history.current();
    if (!current || trace.isBlocked) return false;
    if (!attempt.edit) box.putBack();
    keepReload({ token: current.session.token, expiresAt: current.expiresAt });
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
    if (
      !attempt.edit &&
      (boxText() || recovery === "reset" || returnsToBox(err))
    )
      box.putBack();
    if (err instanceof ApiError && err.status === 410) access.recheck();
    if (recovery === "reset")
      return {
        reset: { lookup: err instanceof UnconfirmedTurn ? attempt : undefined },
      };
    return { retry: retryFor(messages, attempt, err) };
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
    if (!edit && (!interrupted || boxText())) box.putBack();
    check.require({
      interrupted,
      condition: !!edit,
      allowAutomatic: !replay,
      query: edit ? undefined : text,
      capture: attempt.capture,
      agent: toAgent,
    });
  }

  /** A button that says something else never sends a question. */
  function byButton(step: () => void) {
    return () => {
      setPressed(undefined);
      step();
    };
  }

  return {
    sending,
    reason,
    lockReason: lockReason(reason, filterWait),
    /** How often Enter had the notice read. A new element is read again. */
    announced,
    canSubmit,
    pressed,
    setPressed,
    press,
    messages,
    expiring,
    versions,
    retryOverview: history.retryOverview,
    canExportSnapshot: history.canExportSnapshot,
    filterWait,
    editLocked: isOnItsWay(
      sending,
      deadline.isHolding,
      sendWhenReady,
      access.verification,
    ),
    isRunning,
    alternate,
    swap: box.swap,
    canKeepText: box.hasText,
    setFilled: box.setFilled,
    editQuestion: (text: string, exact = false, phrase?: string) => {
      const edited = questionWithoutQuotes(boxText(), phrase);
      if (edited) return edited;
      // A second Edit press must not replace the draft behind the question.
      if (alternate?.isDraft) return boxText() || text;
      return box.swap(
        !exact && alternate ? alternate : previousQuestion({ text, agent }),
      );
    },
    stopWaiting,
    waiting: runningRequest?.waiting ?? null,
    deletionWarning: deletion.warning,
    trace,
    hasSession: opened !== null || !!recording.closing,
    isOwnRecord: isOwnRecord(recording.closing, opened, trace.status),
    countVersion: openCountVersion(opened, trace.isWithdrawing),
    withdrawTrace: byButton(withdrawTrace),
    notice,
    checkingReply: stopped.checking,
    isOffline: stopped.isOffline,
    checkReply: byButton(lookUp),
    mustReset,
    clock,
    epoch,
    access: { ...access, recheck: byButton(access.recheck) },
    draft: box.draft,
    retry: () => {
      if (reload) {
        byButton(loadAgain)();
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
    setAgent: box.setAgent,
    searchInstead: (query: string) => submit(query, { agent: "search" }),
    editConditions: ((edit, label, onReject) =>
      submit(label, { edit, agent }, onReject)) satisfies SubmitEdit,
  };
}

export type SearchSession = ReturnType<typeof useSearchSession>;
