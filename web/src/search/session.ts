import {
  useCallback,
  useEffect,
  useEffectEvent,
  useRef,
  useState,
} from "react";

import type {
  Access,
  ReportInteraction,
  Session,
  TraceStatus,
} from "../api/endpoints";
import { reportInteraction, requestAccess } from "../api/endpoints";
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
  BUSY_RETRY_ATTEMPTS,
  busyRetryAfter,
  decodeOverview,
  decodeReply,
  decodeResetReply,
  decodeTraceReply,
  openSession,
  overviewSources,
  retryWhileBusy,
  sendTurn,
} from "../api/turn";
import limits from "../generated/limits";
import type { PublicTurnReply as Reply } from "../generated/public-types";
import type { LocalizedText } from "../locale";
import { getLocale, localize } from "../locale";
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
import type { OverviewView, SearchMessage } from "./messages";
import { withShownChanges } from "./summary";
import {
  canAutomaticallyVerify,
  canReplay,
  claimReplay,
  clearVerificationText,
  returnedFromVerification,
  startVerification,
  takeVerificationText,
} from "./verification";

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

type OverviewTarget = { session: Session; version: number; cited: number };
type SearchNotice = { message: LocalizedText; tone: "error" | "info" };
type StoppedDraft = { text: string };

function timeIn(milliseconds: number) {
  return Date.now() + milliseconds;
}

function isPast(time: number) {
  return Date.now() >= time;
}

type AccessStatus =
  "checking" | "ready" | "verify" | "unavailable" | "maintenance";
type Verification = {
  phase: "automatic" | "required" | "storage-unavailable" | "leaving";
  // Whether results are on the page, which the visitor would lose by leaving.
  interrupted: boolean;
  // Whether a changed condition brought the check.
  condition: boolean;
  // The question to send after the check, and the agent it goes to.
  query?: string;
  agent?: string;
};

/** Find out whether this browser may search, and send a guest to the check. */
function useAccess({
  showHelp,
  boxText,
  hasConversation,
  endSearch,
  fillBox,
  resend,
}: {
  showHelp: boolean;
  boxText: () => string;
  hasConversation: boolean;
  endSearch: (error?: LocalizedText) => void;
  fillBox: (query: string, agent?: string) => void;
  resend: (query: string, agent?: string) => void;
}) {
  const [status, setStatus] = useState<AccessStatus>("checking");
  const [maintenance, setMaintenance] = useState<LocalizedText>("");
  const [info, setInfo] = useState<Access | null>(null);
  const mode = info?.mode;
  const [verification, setVerification] = useState<Verification | null>(null);
  const [requests, setRequests] = useState(0);
  const [arrivedAt] = useState(Date.now);
  const previous = useRef<Access | null>(null);
  const timer = useRef<number | null>(null);
  // Goes up with each newer search, so that no older question is sent after it.
  const newerSearches = useRef(0);

  const recheck = useCallback(() => {
    setStatus("checking");
    setRequests((value) => value + 1);
  }, []);
  const endCurrentSearch = useEffectEvent(endSearch);
  const restoreText = useEffectEvent(fillBox);
  const resendQuery = useEffectEvent(resend);
  const verifyAccess = useEffectEvent(() => {
    requireCheck({ interrupted: hasConversation });
  });
  const verifyAutomatically = useEffectEvent((attempt: Verification) => {
    timer.current = null;
    if (location.pathname === "/") leaveForCheck(attempt, true);
  });

  useEffect(
    () => () => {
      newerSearches.current++;
    },
    [],
  );

  useEffect(() => {
    let active = true;
    requestAccess()
      .then((value) => {
        if (!active) return;
        const before = previous.current;
        if (
          before &&
          (before.mode !== value.mode ||
            before.principal.kind !== value.principal.kind ||
            before.principal.id !== value.principal.id)
        )
          endCurrentSearch((m) => m.identityChanged);
        previous.current = value;
        setInfo(value);
        setStatus("ready");
      })
      .catch((err: unknown) => {
        if (!active) return;
        if (
          isVerificationRequired(err) &&
          previous.current?.mode !== "private"
        ) {
          verifyAccess();
        } else if (isPublicEntryMaintenance(err)) {
          setMaintenance(() => maintenanceMessage(err));
          setStatus("maintenance");
        } else {
          setStatus("unavailable");
        }
      });
    return () => {
      active = false;
    };
  }, [requests]);

  useEffect(() => {
    const restored = (event: PageTransitionEvent) => {
      if (!event.persisted) return;
      // Recheck the identity before reusing a restored page.
      endCurrentSearch();
      recheck();
    };
    window.addEventListener("pageshow", restored);
    return () => {
      window.removeEventListener("pageshow", restored);
    };
  }, [recheck]);

  useEffect(() => {
    if (showHelp || verification?.phase !== "automatic") return undefined;
    timer.current = window.setTimeout(
      () => {
        verifyAutomatically(verification);
      },
      verification.query ? 1400 : 0,
    );
    return cancelTimer;
  }, [showHelp, verification]);

  useEffect(() => {
    if (showHelp || status === "checking") return;
    const pending = takeVerificationText();
    if (!pending || mode === "private") return;
    const redirected = returnedFromVerification();
    const restoreDraft = (query: string, agent?: string) => {
      restoreText(query, agent);
      if (status === "verify" || !redirected)
        setVerification({
          phase: "required",
          interrupted: false,
          condition: false,
        });
    };
    if ("draft" in pending) {
      restoreDraft(pending.draft);
      return;
    }
    if (
      status !== "ready" ||
      mode !== "anonymous" ||
      !redirected ||
      !canReplay(pending, arrivedAt)
    ) {
      restoreDraft(pending.query, pending.agent);
      return;
    }
    const searches = newerSearches.current;
    void claimReplay(pending).then((claimed) => {
      // A search sent by hand in the meantime replaces this one.
      if (newerSearches.current !== searches) return;
      if (claimed && location.pathname === "/") {
        resendQuery(pending.query, pending.agent);
      } else restoreDraft(pending.query, pending.agent);
    });
  }, [status, mode, arrivedAt, showHelp]);

  function leaveForCheck(
    attempt: Verification,
    automatic: boolean,
    typed = boxText(),
  ) {
    const text = attempt.query
      ? { query: attempt.query, agent: attempt.agent }
      : typed
        ? { draft: typed }
        : undefined;
    const outcome = startVerification(automatic, text);
    setVerification({
      ...attempt,
      phase: outcome === "blocked" ? "required" : outcome,
    });
  }

  function cancelTimer() {
    if (timer.current !== null) window.clearTimeout(timer.current);
    timer.current = null;
  }

  function retryVerification() {
    const required = { interrupted: false, condition: false, ...verification };
    if (verification ? verification.phase === "required" : status === "verify")
      leaveForCheck({ ...required, phase: "required" }, false);
  }

  function confirmVerification() {
    if (verification?.phase === "storage-unavailable")
      leaveForCheck({ ...verification, query: undefined }, false, "");
  }

  function cancelVerification() {
    if (verification?.phase === "storage-unavailable")
      setVerification({ ...verification, phase: "required" });
  }

  function requireCheck({
    allowAutomatic = true,
    condition = false,
    ...check
  }: Partial<Verification> & {
    interrupted: boolean;
    allowAutomatic?: boolean;
  }) {
    setStatus("verify");
    setVerification({
      ...check,
      condition,
      phase:
        allowAutomatic && !check.interrupted && canAutomaticallyVerify()
          ? "automatic"
          : "required",
    });
  }

  /** A newer search takes the place of the one that waits for the check. */
  function dismiss() {
    newerSearches.current++;
    setVerification(null);
  }

  /** The check stays due, but no longer sends the question. */
  function forgetQuestion() {
    cancelTimer();
    clearVerificationText();
    if (verification)
      setVerification({ ...verification, phase: "required", query: undefined });
  }

  function end() {
    cancelTimer();
    clearVerificationText();
    dismiss();
  }

  return {
    // What the page shows, and what the visitor can do about it.
    access: {
      status,
      maintenance,
      info,
      verification,
      recheck,
      retryVerification,
      confirmVerification,
      cancelVerification,
    },
    // What a search does to the check.
    check: { require: requireCheck, dismiss, forgetQuestion, end },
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
  const [captureChoice, setCaptureChoice] = useState(false);
  const [trace, setTrace] = useState<TraceStatus | null>(null);
  const [traceError, setTraceError] = useState<
    "" | "traceResetUnconfirmed" | "traceWithdrawalUnconfirmed"
  >("");
  const [isTraceBusy, setTraceBusy] = useState(false);
  const [captureBlocked, setCaptureBlocked] = useState(false);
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
  const traceBusy = useRef(false);
  const resetting = useRef(false);
  const traceGeneration = useRef(0);
  const overviewTargets = useRef(new Map<string, OverviewTarget>());
  const expiry = useRef<ReturnType<typeof setTimeout> | null>(null);
  const expiresAt = useRef(Infinity);
  const timezone =
    Intl.DateTimeFormat().resolvedOptions().timeZone || "Asia/Taipei";

  useEffect(
    () => () => {
      if (expiry.current) clearTimeout(expiry.current);
      pendingTurn.current?.controller.abort();
      generation.current++;
      traceGeneration.current++;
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
    traceGeneration.current++;
    setHasSession(false);
    setCaptureChoice(false);
    setTrace(traceStatus);
    setTraceError("");
    setCaptureBlocked(false);
    session.current = null;
    activeExport.current = null;
    overviewTargets.current.clear();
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

  function pollTraceStatus(current: Session, traceFence: number) {
    const ownerGeneration = generation.current;
    const identifier = current.trace?.test_session_id;
    if (!identifier) return;
    const isCurrent = () =>
      generation.current === ownerGeneration &&
      traceGeneration.current === traceFence &&
      session.current === current &&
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
        setTrace(next);
        if (
          next.capture_status !== "queued" &&
          next.deletion_status !== "pending"
        )
          return;
      }
    })();
  }

  function applyTurnTrace(
    current: Session,
    next: TraceStatus | undefined,
    traceFence: number,
  ) {
    if (!next || traceFence !== traceGeneration.current) return;
    current.trace = next;
    setTrace(next);
    if (next.capture_status === "queued") pollTraceStatus(current, traceFence);
  }

  async function reset() {
    if (busy.current || traceBusy.current || resetting.current) return;
    resetting.current = true;
    check.forgetQuestion();
    traceGeneration.current++;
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
      if (current?.trace?.test_session_id) {
        setTraceError("traceResetUnconfirmed");
        setCaptureBlocked(true);
      }
    } finally {
      resetting.current = false;
      setResetting(false);
    }
  }

  async function withdrawCapture() {
    const current = session.current;
    if (
      !current?.trace?.test_session_id ||
      traceBusy.current ||
      resetting.current
    )
      return;
    // A late turn response must not restore a choice the user has withdrawn.
    traceGeneration.current++;
    traceBusy.current = true;
    setTraceBusy(true);
    setCaptureBlocked(true);
    setTraceError("");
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
      if (session.current !== current) return;
      if (response.enabled) throw new Error("trace_not_stopped");
      current.trace = response;
      setTrace(response);
      setCaptureChoice(false);
      setCaptureBlocked(false);
      if (response.deletion_status === "pending")
        pollTraceStatus(current, traceGeneration.current);
    } catch {
      if (session.current !== current) return;
      setTraceError("traceWithdrawalUnconfirmed");
    } finally {
      traceBusy.current = false;
      setTraceBusy(false);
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
      [busy, resetting, traceBusy].some((ref) => ref.current) ||
      captureBlocked ||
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
      current = await openSession(captureChoice, attempt.signal);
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
      traceGeneration: ++traceGeneration.current,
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
    setTrace(opened.trace ?? null);
    checkCapture(opened.trace);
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

  function checkCapture(status: TraceStatus | undefined) {
    const enabled = !!status?.enabled;
    if (enabled && !captureChoice) throw new Error("unexpected_capture");
    if (enabled || !captureChoice) return;
    const refusal = status?.capture_status;
    if (refusal === "visitor_limit") {
      setNotice({ message: (m) => m.traceVisitorLimit, tone: "info" });
    } else if (refusal === "session_limit" || refusal === "unavailable") {
      setNotice({ message: (m) => m.traceNotStarted, tone: "info" });
    } else {
      throw new Error("capture_not_confirmed");
    }
    setCaptureChoice(false);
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
      applyTurnTrace(current, sent.trace, attempt.traceGeneration);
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
    applyTurnTrace(current, reply.trace, attempt.traceGeneration);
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
      overviewTargets.current.set(id, {
        session: current,
        version: reply.version,
        cited,
      });
      void loadOverview(id);
    }
  }

  function interactionReport(
    current: Session,
    { version, interaction }: Reply,
  ): ReportInteraction | undefined {
    if (!interaction) return undefined;
    return (action) =>
      session.current === current
        ? reportInteraction(action, current.token, version, interaction)
        : Promise.reject(new Error("interaction_session_ended"));
  }

  /** Say what went wrong. Return false when only the browser check is due. */
  function applyFailure(attempt: Attempt, err: unknown) {
    // Expiry invalidates failed replies as well as successful ones.
    if (isStale(attempt)) return undefined;
    const current = attempt.session;
    if (current) applyTurnTrace(current, traceOf(err), attempt.traceGeneration);
    if (isVerificationRequired(err) && access.info?.mode === "anonymous") {
      holdForVerification(attempt);
      return false;
    }
    const { recovery, message } = classifySearchError(err, access.info);
    offerRecovery(attempt, err, recovery);
    const declined = !current && isRecordingDeclined(err);
    if (declined) setCaptureChoice(false);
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

  function setOverview(id: string, overview: OverviewView) {
    setMessages((prev) =>
      prev.map((message) =>
        message.id === id ? { ...message, overview } : message,
      ),
    );
  }

  // The website allows one overview per turn. It runs beside the next turn,
  // so it never sets the turn's busy flag; a reset or expiry discards it.
  async function loadOverview(id: string) {
    const target = overviewTargets.current.get(id);
    if (!target) return;
    const locale = getLocale();
    const ownerGeneration = generation.current;
    const isCurrent = () =>
      generation.current === ownerGeneration &&
      session.current === target.session;
    setOverview(id, { state: "loading" });
    try {
      const sent = await retryWhileBusy(
        () => {
          // A newer version ends the offer of a summary for this one.
          if (target.session.version !== target.version)
            throw new Error("overview_superseded");
          return request<unknown>(
            "/api/overview",
            { version: target.version, locale },
            target.session.token,
            "POST",
            55_000,
          );
        },
        isCurrent,
        BUSY_RETRY_ATTEMPTS,
      );
      if (sent === null || !isCurrent()) return;
      const overview = decodeOverview(sent, target.version, target.cited);
      overviewTargets.current.delete(id);
      setOverview(
        id,
        overview.status === "ok"
          ? { state: "ready", sentences: overview.sentences }
          : {
              state: "failed",
              message: (m) => m.overviewUnavailable,
              retry: false,
            },
      );
    } catch (err) {
      if (!isCurrent()) return;
      // Only a request the website did not accept can be sent again.
      const maintenance = isPublicEntryMaintenance(err);
      const retry =
        maintenance || (err instanceof ApiError && err.status === 429);
      if (!retry) overviewTargets.current.delete(id);
      setOverview(id, {
        state: "failed",
        message: maintenance
          ? maintenanceMessage(err)
          : retry
            ? (m) => m.overviewBusy
            : (m) => m.overviewUnavailable,
        retry,
      });
    }
  }

  return {
    messages,
    retryOverview: (id: string) => void loadOverview(id),
    canExportSnapshot: (snapshot: ResultExportSnapshot) =>
      session.current !== null && activeExport.current === snapshot,
    isRunning,
    stopWaiting,
    canRestartStoppedTurn: canRestart,
    waiting,
    isResetting,
    captureChoice,
    setCaptureChoice,
    trace,
    traceError,
    isTraceBusy,
    captureBlocked,
    hasSession,
    withdrawCapture,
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
