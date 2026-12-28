import { useEffect, useEffectEvent, useRef, useState } from "react";

import type { Session } from "../api/endpoints";
import {
  ApiError,
  classifySearchError,
  InvalidTurnResponse,
  isPublicEntryMaintenance,
  isSessionChanged,
  isVerificationRequired,
  UnconfirmedTurn,
  withReference,
} from "../api/errors";
import type { ConditionEdit, TurnReconciliation } from "../api/turn";
import { decodeReply, openSession, sendTurn } from "../api/turn";
import type { LocalizedText } from "../locale";
import { localize } from "../locale";
import { useRetryCountdown } from "../search-progress";
import { useAccess } from "./access";
import type { Attempt, AttemptOptions, NewAttempt, Retry } from "./attempt";
import {
  agentOf,
  isRecordingDeclined,
  isRefusedAsWritten,
  newAttempt,
  newSubmission,
  retryFor,
  traceOf,
} from "./attempt";
import { useConversation } from "./conversation";
import { useSearchExpiry } from "./expiry";
import type { Alternate } from "./question-texts";
import {
  MAX_QUERY_LENGTH,
  previousQuestion,
  queryTooLong,
  questionTexts,
  questionWithoutQuotes,
} from "./question-texts";
import { useReloadStorage } from "./reload-storage";
import {
  checkUntil,
  readReload,
  resumeSearch,
  searchEnded,
} from "./resume-after-reload";
import type { Turn } from "./running-request";
import { useRunningRequest } from "./running-request";
import { isOwnRecord, openCountVersion, useDeletion } from "./shared-search";
import { useStoppedReply } from "./stopped";
import { canReplay } from "./verification";

type Draft = { text: string; agent?: string };

/** A question that waited for the check stays, unless it is the one sent. */
function unsentText(waiting: Draft | undefined, sent: Draft) {
  if (!waiting || waiting.text === sent.text) return undefined;
  return { ...waiting, isDraft: true };
}

type Notice = {
  message: LocalizedText;
  tone: "error" | "info";
} & (
  | { retry?: Retry; reset?: never; resume?: never }
  | {
      // Whether there is a question to keep, and an answer to look for.
      reset: { keep?: boolean; lookup?: Attempt };
      retry?: never;
      resume?: boolean;
    }
);

function reloadFailed(sendWhenReady = false): Notice {
  return {
    message: (m) =>
      sendWhenReady
        ? m.reloadUnavailable + " " + m.accessNotSent
        : m.reloadUnavailable,
    tone: "error",
    reset: {},
    resume: true,
  };
}

function lookupMessage(sent?: TurnReconciliation): LocalizedText {
  if (!sent || "reply" in sent) return (m) => m.replyUnknown;
  if ("committedVersion" in sent) return (m) => m.turnResultMissing;
  if (sent.uncommitted === "unknown") return (m) => m.replyUnknown;
  if (sent.uncommitted === "not_admitted") return (m) => m.turnNotAdmitted;
  return (m) => m.turnUnavailable;
}

function restoredNotice(
  saved: NonNullable<Awaited<ReturnType<typeof resumeSearch>>>,
  refreshing: boolean,
  cancelled: boolean,
): Notice {
  if (cancelled) return { tone: "info", message: (m) => m.stoppedUnsent };
  if (saved.reply) return { tone: "info", message: (m) => m.replyRecovered };
  if (saved.topK && !saved.summary)
    return { tone: "info", message: lookupMessage(saved.sent) };
  return {
    message: (m) => (refreshing ? m.searchUpdated : m.resumedSearch),
    tone: "info",
  };
}

function resetFor(attempt: Attempt, checkReply: boolean) {
  return {
    keep: !attempt.edit,
    lookup: checkReply ? attempt : undefined,
  };
}

export function useSearchSession(
  showHelp: boolean,
  readBox: () => string | undefined,
) {
  const [sendWhenReady, setSendWhenReady] = useState<string>();
  const boxText = () => readBox() ?? "";
  const history = useConversation();
  const { messages, versions, clock, opened, epoch } = history.conversation;
  const { trace, recording, changeMessages } = history;
  const [feedback, setNotice] = useState<Notice | null>(null);
  const [filterUntil, setFilterUntil] = useState<number | null>(null);
  const filterWaiting = useRetryCountdown(filterUntil) > 0;
  const [reload, setReload] = useState(() => readReload());
  const [draft, setDraft] = useState<{ text: string; clear?: string } | null>(
    null,
  );
  const [alternate, setAlternate] = useState<Alternate | null>(null);
  // The newest question that has no answer yet and isn't back in the box. If
  // the conversation goes, for whatever reason, it returns to the box.
  const unanswered = useRef<Draft>(undefined);
  const [agent, setAgent] = useState<string>();
  const checking = useRef<{
    submitting?: boolean;
    controller: AbortController;
    done: Promise<boolean>;
  } | null>(null);
  useEffect(() => () => checking.current?.controller.abort(), [opened, reload]);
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
    sendWhenReady,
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
      // A controlled textarea can revert a live change on the next render.
      const live = readBox();
      if (sendWhenReady && live !== sendWhenReady)
        setDraft({ text: live ?? "", clear: sendWhenReady });
      if (reload) void resume(reload);
    },
    endSearch(error, returning) {
      const saved = returning ? storage.returning() : undefined;
      work.cancel();
      recording.forgetDeletion();
      clearSession({ saved, forget: !!error });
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
    reload && access.status === "unavailable"
      ? reloadFailed(!!sendWhenReady)
      : feedback;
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

  /** End the search, and return the text that stays in the box. */
  function clearSession({
    saved,
    forget = false,
  }: { saved?: typeof reload; forget?: boolean } = {}) {
    checking.current?.controller.abort();
    checking.current = null;
    stopped.cancel();
    setFilterUntil(null);
    history.clear();
    check.end();
    setSendWhenReady(undefined);
    storage.clear(saved);
    setReload(saved);
    setNotice(null);
    if (!forget) return returnQuestion();
    unanswered.current = undefined;
    setDraft(null);
    setAlternate(null);
    setAgent(undefined);
    return "";
  }

  /** Put the question without an answer back, and return the box's text. */
  function returnQuestion(question = unanswered.current) {
    unanswered.current = undefined;
    return keepText(question);
  }

  function restore(saved: Parameters<typeof history.restore>[0]) {
    history.restore(saved);
    if (saved.reply) unanswered.current = undefined;
    return returnQuestion();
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

  async function resume(handle: NonNullable<typeof reload>, cancelled = false) {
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
      const text = restore(saved);
      setReload(undefined);
      const outcome = restoredNotice(saved, !!opened, cancelled);
      setNotice(turnLimit(saved.session, outcome, text));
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

  function reset(keepQuestion = false) {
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
    // While the search has to load again, no other button keeps the question.
    clearSession({ forget: !keepQuestion && !reload });
    if (access.status === "verify") access.recheck();
    deletion.start(target, opening, withdrawal, recording);
  }

  function turnLimit(
    current: Session,
    outcome: Notice | null = null,
    text = boxText(),
  ) {
    if (current.version < current.max_turns) return outcome;
    return {
      message: (m) =>
        outcome
          ? `${localize(outcome.message, m)} ${m.turnLimit}`
          : m.turnLimit,
      tone: "error",
      reset: { keep: !!text && text !== requiredReset?.lookup?.text },
    } satisfies Notice;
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
    storage.clear(handle);
    setReload(handle);
    void resume(handle, true);
  }

  function stopWaiting() {
    const pending = work.current();
    if (!pending) return;
    const active = work.owns(pending);
    work.cancel();
    if (!active) return;
    if (pending.kind === "resume") {
      stopRecovery();
      return;
    }
    const { attempt } = pending;
    if (!attempt.edit) returnQuestion();
    if (attempt.id)
      changeMessages((prev) =>
        prev.map((message) =>
          message.id === attempt.id ? { ...message, stopped: true } : message,
        ),
      );
    // A disconnected turn can still commit against this session.
    setNotice(
      attempt.lookup
        ? {
            tone: "info",
            message: (m) => m.stoppedSent,
            reset: { keep: true, lookup: attempt },
          }
        : { tone: "info", message: (m) => m.stoppedUnsent },
    );
  }

  const disabled = !canSearch();

  function draftMode() {
    if (work.drafting) return "turn";
    if (
      runningRequest?.operation.kind === "resume" ||
      access.status === "checking" ||
      access.status === "unavailable"
    )
      return "access";
    return undefined;
  }

  function canSearch() {
    return (
      !runningRequest &&
      !reload &&
      !trace.isBlocked &&
      !mustReset &&
      access.verification?.phase !== "leaving" &&
      access.status === "ready"
    );
  }

  function canSend(message: NewAttempt) {
    // An edit sends its ID or values. Its label stays in the transcript.
    if (!message.edit && queryTooLong(message.text)) {
      setError((m) => m.queryLength(MAX_QUERY_LENGTH));
      return false;
    }

    return !!history.current() || !(message.edit || message.searchAnyway);
  }

  function canSubmit() {
    return !isBusy() && !disabled;
  }

  function submission(text: string, options: AttemptOptions) {
    if (!text || !canSubmit() || (options.edit && filterWaiting)) return null;
    if (checking.current?.submitting) {
      if (!options.edit) keepText({ text, agent });
      return null;
    }
    const message = newAttempt(text, messages, options, trace.isChosen);
    return canSend(message) ? message : null;
  }

  async function submit(
    query: LocalizedText,
    options: AttemptOptions & { fromBox?: boolean } = { agent, fromBox: true },
    onReject?: (message: LocalizedText, until?: number | null) => boolean,
  ): Promise<boolean> {
    const message = submission(localize(query), options);
    if (!message) return false;
    const delayed = history.expired();
    if (delayed && !(await confirmSearch(message))) return false;
    prepareBox(message, options.fromBox && !delayed, check.dismiss());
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
    if (!message.edit) returnQuestion(message);
    return (await checkDeadline(true)) && canSubmit();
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
      returnQuestion();
      return false;
    }
    const sent = await sendAttempt(turn, current);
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
    return work.owns(turn) && (!history.expired() || (await checkDeadline()));
  }

  function prepareBox(message: NewAttempt, fromBox = false, waiting?: Draft) {
    if (message.edit) return;
    unanswered.current = message;
    // The composer already read the field after blur.
    const typed = fromBox ? "" : boxText() || message.replay?.followUp || "";
    const previous = unsentText(waiting, message) ?? alternate;
    const next = questionTexts({ text: typed, agent }, previous, message, true);
    setAlternate(next.alternate);
    const box = next.box ?? { text: "", agent: message.agent };
    setDraft({ text: box.text, clear: message.text });
    setAgent(agentOf(box.agent));
  }

  /** A background tab or a sleeping computer can hold the timer back. */
  function endIfDue() {
    if (!history.expired()) return false;
    void checkDeadline();
    return true;
  }

  async function checkDeadline(submitting = false) {
    const current = history.current();
    if (!current || reload) return false;
    if (checking.current) {
      if (submitting) checking.current.submitting = true;
      return checking.current.done;
    }
    const controller = new AbortController();
    const done = confirmDeadline(current, controller).finally(() => {
      if (checking.current?.controller === controller) checking.current = null;
    });
    checking.current = { controller, done, submitting };
    return done;
  }

  async function confirmDeadline(
    current: NonNullable<typeof opened>,
    controller: AbortController,
  ) {
    const { session, expiresAt } = current;
    const handle = { token: session.token, expiresAt };
    const owns = () =>
      history.current() === current && !controller.signal.aborted;
    try {
      const saved = await resumeSearch(handle, controller.signal);
      if (!owns()) return false;
      if (!saved) {
        expireSession();
        return false;
      }
      if (saved.session.version === session.version) {
        history.extend(current, saved.expiresAt, saved.extensions);
        recording.update(session, saved.session.trace, recording.generation());
        return true;
      }
      work.cancel();
      const text = restore(saved);
      storage.clear();
      const outcome: Notice = {
        message: (m) => m.searchUpdated,
        tone: "info",
      };
      setNotice(turnLimit(saved.session, outcome, text));
    } catch (err) {
      if (!owns()) return false;
      if (searchEnded(err)) expireSession();
      else {
        work.cancel();
        if (unanswered.current) returnQuestion();
        storage.clear(handle);
        setReload(handle);
        resumeFailed(err);
      }
    }
    return false;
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
    const { isDraft, original } = next;
    setAlternate(text ? { text, agent, isDraft: !isDraft, original } : null);
    setAgent(agentOf(next.agent));
    return next.text;
  }

  function expireSession() {
    const held = notice?.retry?.afterExpiry;
    work.expire();
    const text = clearSession();
    if (held) {
      const { message, tone, retry } = notice;
      const until = retry?.until ?? null;
      setNotice({ message, tone, retry: { query: held, until } });
    } else if (text)
      setNotice({ message: (m) => m.previousSearchExpired, tone: "info" });
    else
      setNotice({ tone: "error", message: (m) => m.sessionExpired, reset: {} });
  }

  const expiring = useSearchExpiry(
    history,
    !!reload,
    !disabled,
    expireSession,
    () => {
      void checkDeadline();
    },
  );

  function sendAttempt(turn: Turn, current: Session) {
    const { attempt, controller } = turn;
    const timezone =
      Intl.DateTimeFormat().resolvedOptions().timeZone || "Asia/Taipei";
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
        storage.beforePost(
          { token: current.token, expiresAt: openedSession.expiresAt },
          lookup,
        );
      },
    );
  }

  function stoppedFailure(attempt: Attempt, error: unknown) {
    if (!requiredReset || offerRefresh(attempt, error)) return;
    const { message } = classifySearchError(error);
    const actions = isSessionChanged(error)
      ? { keep: requiredReset.keep }
      : requiredReset;
    setNotice({ message, tone: "error", reset: actions });
  }

  function applyStopped(
    attempt: Attempt,
    current: Session,
    sent: TurnReconciliation,
  ) {
    if ("uncommitted" in sent) {
      recording.update(current, sent.trace, attempt.traceGeneration);
      setNotice({
        ...(sent.uncommitted === "unknown" ? { reset: requiredReset } : {}),
        message: withReference(lookupMessage(sent), sent.requestId),
        tone: "info",
      });
      return;
    }
    applySent(attempt, current, sent);
    if ("reply" in sent && !attempt.edit && boxText() === attempt.text)
      setDraft({ text: "", clear: attempt.text });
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
    let text: string | undefined;
    if (!attempt.edit) {
      if ("reply" in sent) unanswered.current = undefined;
      // Without a reply, the visitor gets the question back.
      else text = returnQuestion();
    }
    if ("uncommitted" in sent) {
      recording.update(current, sent.trace, attempt.traceGeneration);
      const message = withReference(lookupMessage(sent), sent.requestId);
      setNotice(
        sent.uncommitted === "unknown"
          ? {
              message,
              tone: "error",
              reset: resetFor(attempt, true),
            }
          : {
              message,
              tone: "error",
              retry: retryFor(messages, attempt, undefined, sent),
            },
      );
      return false;
    }
    let applied = false;
    if ("committedVersion" in sent)
      history.missing(current, sent.committedVersion);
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
    if (current.version >= current.max_turns)
      setNotice(turnLimit(current, null, text));
    return applied;
  }

  function applyFailure(
    attempt: Attempt,
    err: unknown,
    onReject?: (message: LocalizedText, until?: number | null) => boolean,
  ) {
    const current = attempt.session;
    if (current)
      recording.update(current, traceOf(err), attempt.traceGeneration);
    if (isVerificationRequired(err) && access.info?.mode === "anonymous") {
      holdForVerification(attempt);
      return;
    }
    forgetUnavailable(attempt, err);
    if (offerRefresh(attempt, err)) return;
    const { recovery, message } = classifySearchError(
      err,
      access.info,
      messages.some((item) => item.result?.search?.cards.length),
    );
    const action = offerRecovery(attempt, err, recovery);
    if (err instanceof ApiError && onReject?.(message, action.retry?.until)) {
      removeRefusedEdit(attempt, action, message);
      return;
    }
    showFailure(attempt, err, message, action);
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
        ? (m) => `${localize(message, m)} ${m.traceDidNotStart}`
        : message,
      tone: isPublicEntryMaintenance(err) ? "info" : "error",
    });
  }

  function offerRefresh(attempt: Attempt, err: unknown) {
    if (!isSessionChanged(err)) return false;
    if (!opened || !versions.length || trace.isBlocked) return false;
    if (!attempt.edit) returnQuestion();
    const handle = {
      token: opened.session.token,
      expiresAt: opened.expiresAt,
    };
    storage.clear(handle);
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
    if (
      !attempt.edit &&
      (boxText() ||
        recovery === "reset" ||
        isPublicEntryMaintenance(err) ||
        isRefusedAsWritten(err))
    )
      returnQuestion();
    if (err instanceof ApiError && err.status === 410) access.recheck();
    if (recovery === "reset")
      return { reset: resetFor(attempt, err instanceof UnconfirmedTurn) };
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
    if (!edit && (!interrupted || boxText())) returnQuestion();
    check.require({
      interrupted,
      condition: !!edit,
      allowAutomatic: !replay,
      query: edit ? undefined : text,
      capture: attempt.capture,
      agent: toAgent,
    });
  }

  return {
    sendWhenReady,
    setSendWhenReady,
    messages,
    expiring,
    versions,
    retryOverview: history.retryOverview,
    canExportSnapshot: history.canExportSnapshot,
    disabled,
    filterWaiting,
    isRunning,
    drafting: draftMode(),
    alternate,
    swap,
    editQuestion: (text: string, exact = false, phrase?: string) => {
      const edited = questionWithoutQuotes(boxText(), phrase);
      if (edited) return edited;
      // A second Edit press must not replace the draft behind the question.
      if (alternate?.isDraft) return boxText() || text;
      return swap(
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
    withdrawTrace: () => {
      if (recording.closing) {
        if (trace.error) void recording.withdraw(recording.closing);
        return;
      }
      const current = history.current();
      if (current) {
        storage.clear();
        history.withdraw(current.session);
      }
    },
    notice,
    checkingReply: stopped.checking,
    checkReply: async () => {
      if (!isBusy()) await stopped.check();
    },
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
      onReject?: (message: LocalizedText, until?: number | null) => boolean,
    ) => submit(label, { edit, agent }, onReject),
  };
}
