import {
  useCallback,
  useEffect,
  useEffectEvent,
  useRef,
  useState,
} from "react";

import type {
  Access,
  ConditionTools,
  OverviewSentence,
  ReportInteraction,
  Session,
  TraceStatus,
  TurnResult,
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
import type { ConditionEdit, TurnSubmission, TurnWait } from "../api/turn";
import {
  BUSY_RETRY_ATTEMPTS,
  busyRetryAfter,
  decodeOverview,
  decodeReply,
  decodeSession,
  decodeTraceReply,
  MAX_LOOKUP_ATTEMPTS,
  newTurnAttempt,
  overviewSources,
  retryWhileBusy,
  sendTurn,
} from "../api/turn";
import limits from "../generated/limits";
import type { LocalizedText } from "../locale";
import { getLocale, localize } from "../locale";
import { isMapArea } from "../map-area";
import type { ResultExportSnapshot } from "./export";
import { createResultExport } from "./export";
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

export const DEFAULT_RESULT_LIMIT = 10;
const EXPANDED_RESULT_LIMIT = 20;
export const MAX_QUERY_LENGTH = limits.queryLength;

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

export type OverviewView =
  | { state: "loading" }
  | { state: "ready"; sentences: OverviewSentence[] }
  | { state: "failed"; message: LocalizedText; retry: boolean };

export type SearchMessage = {
  id: string;
  role: "user" | "assistant";
  text: string;
  localizedText?: LocalizedText;
  result?: TurnResult;
  expandedResults?: boolean;
  requestedTopK?: number;
  conditionTools?: ConditionTools | null;
  exportSnapshot?: ResultExportSnapshot | null;
  overview?: OverviewView;
  reportInteraction?: ReportInteraction;
  stopped?: boolean;
};

type OverviewTarget = { session: Session; version: number; cited: number };
type RetryQuery = {
  text: string;
  topK: number;
  edit?: ConditionEdit;
  submission?: TurnSubmission;
  recoveryAttempts?: readonly string[];
  freshSession?: boolean;
};
type Verification = {
  phase: "automatic" | "required" | "storage-unavailable" | "leaving";
  interrupted: boolean;
  condition: boolean;
  query?: string;
};
type SearchNotice = { message: LocalizedText; tone: "error" | "info" };
type StoppedDraft = { text: string };

export function useSearchSession(showHelp: boolean) {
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
  const [access, setAccess] = useState<
    "checking" | "ready" | "verify" | "unavailable" | "maintenance"
  >("checking");
  const [accessMaintenance, setAccessMaintenance] = useState<LocalizedText>("");
  const [accessInfo, setAccessInfo] = useState<Access | null>(null);
  const [verification, setVerification] = useState<Verification | null>(null);
  const [draft, setDraft] = useState<string | null>(null);
  const [arrivedAt] = useState(Date.now);
  const verificationTimer = useRef<number | null>(null);
  const [retryQuery, setRetryQuery] = useState<RetryQuery | null>(null);
  const maintenanceDraft = useRef<RetryQuery | null>(null);
  // When a busy refusal suggests sending the failed search again.
  const [retryAt, setRetryAt] = useState<number | null>(null);
  const [accessAttempt, setAccessAttempt] = useState(0);
  const previousAccess = useRef<Access | null>(null);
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
  const traceBusy = useRef(false);
  const resetting = useRef(false);
  const traceGeneration = useRef(0);
  const overviewTargets = useRef(new Map<string, OverviewTarget>());
  const expiry = useRef<ReturnType<typeof setTimeout> | null>(null);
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

  function setError(message: LocalizedText) {
    setNotice({ message, tone: "error" });
  }

  const recheckAccess = useCallback(() => {
    setAccess("checking");
    setAccessAttempt((value) => value + 1);
  }, []);
  const clearSessionForAccess = useEffectEvent(() => clearSession());
  const verifyAccess = useEffectEvent(() => {
    requireVerification(messages.length > 0);
  });
  const replayVerifiedQuery = useEffectEvent((query: string) => {
    void submit(query, undefined, undefined, true);
  });

  useEffect(() => {
    let active = true;
    requestAccess()
      .then((value) => {
        if (!active) return;
        const previous = previousAccess.current;
        if (
          previous &&
          (previous.mode !== value.mode ||
            previous.principal.kind !== value.principal.kind ||
            previous.principal.id !== value.principal.id)
        ) {
          clearSessionForAccess();
          setMustReset(false);
          setError((m) => m.identityChanged);
        }
        previousAccess.current = value;
        setAccessInfo(value);
        setAccess("ready");
      })
      .catch((err) => {
        if (!active) return;
        if (
          isVerificationRequired(err) &&
          previousAccess.current?.mode !== "private"
        ) {
          verifyAccess();
        } else if (isPublicEntryMaintenance(err)) {
          setAccessMaintenance(() => maintenanceMessage(err));
          setAccess("maintenance");
        } else {
          setAccess("unavailable");
        }
      });
    return () => {
      active = false;
    };
  }, [accessAttempt]);

  useEffect(() => {
    const restored = (event: PageTransitionEvent) => {
      if (!event.persisted) return;
      // Recheck the identity before reusing a restored page.
      clearSessionForAccess();
      setMustReset(false);
      setNotice(null);
      setVerification(null);
      recheckAccess();
    };
    window.addEventListener("pageshow", restored);
    return () => window.removeEventListener("pageshow", restored);
  }, [recheckAccess]);

  useEffect(() => {
    if (showHelp || verification?.phase !== "automatic") return undefined;
    verificationTimer.current = window.setTimeout(
      () => {
        verificationTimer.current = null;
        if (location.pathname === "/")
          navigateToVerification(verification, true);
      },
      verification.query ? 1400 : 0,
    );
    return cancelVerificationTimer;
  }, [showHelp, verification]);

  useEffect(() => {
    if (showHelp || access === "checking") return;
    const pending = takeVerificationText();
    if (!pending || accessInfo?.mode === "private") return;
    const redirected = returnedFromVerification();
    const restoreDraft = (query: string) => {
      setDraft(query);
      if (access === "verify" || !redirected)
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
      access !== "ready" ||
      accessInfo?.mode !== "anonymous" ||
      !redirected ||
      !canReplay(pending, arrivedAt)
    ) {
      restoreDraft(pending.query);
      return;
    }
    const ownerGeneration = generation.current;
    void claimReplay(pending).then((claimed) => {
      if (generation.current !== ownerGeneration) return;
      if (claimed && location.pathname === "/") {
        replayVerifiedQuery(pending.query);
      } else restoreDraft(pending.query);
    });
  }, [access, accessInfo?.mode, arrivedAt, showHelp]);

  function requireVerification(
    interrupted: boolean,
    query?: string,
    condition = false,
    allowAutomatic = true,
  ) {
    setAccess("verify");
    setVerification({
      phase:
        allowAutomatic && !interrupted && canAutomaticallyVerify()
          ? "automatic"
          : "required",
      interrupted,
      condition,
      query,
    });
    if (!interrupted && query) setDraft(query);
  }

  function navigateToVerification(
    attempt: Verification,
    automatic: boolean,
    typed?: string,
  ) {
    const text = attempt.query
      ? { query: attempt.query }
      : typed
        ? { draft: typed }
        : undefined;
    const outcome = startVerification(automatic, text);
    setVerification({
      ...attempt,
      phase: outcome === "blocked" ? "required" : outcome,
    });
  }

  function cancelVerificationTimer() {
    if (verificationTimer.current !== null)
      window.clearTimeout(verificationTimer.current);
    verificationTimer.current = null;
  }

  function retryVerification(typed: string) {
    if (verification?.phase === "required")
      navigateToVerification(verification, false, typed);
    else if (!verification && access === "verify")
      navigateToVerification(
        { phase: "required", interrupted: false, condition: false },
        false,
        typed,
      );
  }

  function confirmVerification() {
    if (verification?.phase === "storage-unavailable")
      navigateToVerification({ ...verification, query: undefined }, false);
  }

  function cancelVerification() {
    if (verification?.phase === "storage-unavailable")
      setVerification({ ...verification, phase: "required" });
  }

  function clearSession(traceStatus: TraceStatus | null = null) {
    generation.current++;
    stoppedDraft.current = null;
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
    cancelVerificationTimer();
    clearVerificationText();
    setVerification(null);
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
    cancelVerificationTimer();
    clearVerificationText();
    if (verification)
      setVerification({ ...verification, phase: "required", query: undefined });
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
          clearedTrace = decodeTraceReply(response);
          if (clearedTrace.enabled) throw new Error("trace_not_stopped");
        }
      }
      if (generation.current !== ownerGeneration || session.current !== current)
        return;
      const retained = stoppedDraft.current;
      clearSession(clearedTrace);
      if (retained) {
        setDraft(retained.text);
      }
      if (access === "verify") recheckAccess();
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
    const retained = pending.draft ?? {
      text: currentDraft,
    };
    setDraft(retained.text);
    if (pending.id)
      setMessages((prev) =>
        prev.map((message) =>
          message.id === pending.id ? { ...message, stopped: true } : message,
        ),
      );
    if (pending.sent) {
      stoppedDraft.current = retained;
      // A disconnected turn can still commit against this session.
      setMustReset(true);
    }
    setNotice({
      tone: "info",
      message: pending.sent ? (m) => m.stoppedSent : (m) => m.stoppedUnsent,
    });
  }

  async function submit(
    query: LocalizedText,
    retry?: RetryQuery,
    edit = retry?.edit,
    replay = false,
    searchAnyway?: string,
  ) {
    const text = localize(query);
    if (
      !text ||
      ((edit !== undefined || searchAnyway !== undefined) &&
        session.current === null) ||
      busy.current ||
      resetting.current ||
      traceBusy.current ||
      captureBlocked ||
      mustReset ||
      verification?.phase === "leaving" ||
      access !== "ready"
    )
      return undefined;
    if (queryTooLong(text)) {
      setRetryQuery(null);
      setError((m) => m.queryLength(MAX_QUERY_LENGTH));
      return undefined;
    }
    busy.current = true;
    setRunning(true);
    setNotice(null);
    setRetryQuery(null);
    setDraft(null);
    maintenanceDraft.current = null;
    setVerification(null);
    const attemptId =
      edit?.op === "repeat" || (retry && !retry.freshSession)
        ? null
        : String(++nextMessageId.current);
    const controller = new AbortController();
    const { signal } = controller;
    const pending = {
      controller,
      id: attemptId,
      draft: edit ? undefined : { text },
      sent: false,
    };
    pendingTurn.current = pending;
    if (attemptId) {
      setMessages((prev) => [
        ...prev,
        {
          id: attemptId,
          role: "user",
          text,
          ...(typeof query === "function" && { localizedText: query }),
        },
      ]);
    }
    const ownerGeneration = generation.current;
    // A newer attempt invalidates status responses from an earlier turn.
    const turnTraceGeneration = ++traceGeneration.current;
    const committedArea = [...messages]
      .reverse()
      .find((message) => message.result)?.result?.state.place;
    const mapSearch =
      isMapArea(committedArea) ||
      (edit && "value" in edit && edit.value.group === "place");
    const requestedTopK =
      retry?.topK ??
      (edit?.op === "repeat" || mapSearch
        ? EXPANDED_RESULT_LIMIT
        : DEFAULT_RESULT_LIMIT);
    const recoveryAttempts = retry?.recoveryAttempts ?? [];
    let current = session.current;
    let submission = retry?.submission;
    try {
      if (!current) {
        current = decodeSession(
          await request<unknown>(
            "/api/session",
            captureChoice
              ? {
                  capture: true,
                  notice_version:
                    accessInfo?.trace_policy?.notice_version ??
                    "search-trace-v2",
                }
              : {},
            undefined,
            undefined,
            undefined,
            signal,
          ),
        );
        if (signal.aborted || generation.current !== ownerGeneration)
          return undefined;
        session.current = current;
        setHasSession(true);
        setTrace(current.trace ?? null);
        if (captureChoice && !current.trace?.enabled) {
          const status = current.trace?.capture_status;
          if (status === "visitor_limit") {
            setNotice({ message: (m) => m.traceVisitorLimit, tone: "info" });
          } else if (status === "session_limit" || status === "unavailable") {
            setNotice({ message: (m) => m.traceNotStarted, tone: "info" });
          } else {
            throw new Error("capture_not_confirmed");
          }
          setCaptureChoice(false);
        }
        if (!captureChoice && current.trace?.enabled)
          throw new Error("unexpected_capture");
        expiry.current = setTimeout(() => {
          const held = maintenanceDraft.current;
          const retained = stoppedDraft.current;
          clearSession();
          if (held) {
            maintenanceDraft.current = held;
            setDraft(held.text);
            setRetryQuery(held);
            return;
          }
          if (retained) {
            setDraft(retained.text);
            setMustReset(false);
            setNotice({
              message: (m) => m.previousSearchExpired,
              tone: "info",
            });
            return;
          }
          setMustReset(true);
          setError((m) => m.sessionExpired);
        }, current.expires_in * 1000);
      }
      const active = current;
      submission = {
        ...(submission ?? {
          ...(edit
            ? { edit }
            : {
                query: text,
                search_anyway: searchAnyway,
              }),
          top_k: requestedTopK,
          timezone,
          version: active.version,
        }),
        attempt:
          previousAccess.current?.mode === "private" ? newTurnAttempt() : null,
      };
      pending.sent = true;
      const sent = await sendTurn(
        submission,
        active.token,
        () =>
          !signal.aborted &&
          generation.current === ownerGeneration &&
          session.current === active,
        setWaiting,
        recoveryAttempts,
        replay ? 0 : undefined,
        signal,
      );
      if (
        sent === null ||
        signal.aborted ||
        generation.current !== ownerGeneration ||
        session.current !== current
      )
        return undefined;
      if ("uncommitted" in sent) {
        applyTurnTrace(current, sent.trace, turnTraceGeneration);
        setRetryQuery({
          text,
          topK: requestedTopK,
          edit,
          submission,
          recoveryAttempts: sent.recoveryAttempt
            ? [
                ...recoveryAttempts.filter((id) => id !== sent.recoveryAttempt),
                sent.recoveryAttempt,
              ].slice(1 - MAX_LOOKUP_ATTEMPTS)
            : recoveryAttempts,
        });
        setRetryAt(null);
        setError((m) => m.turnUnavailable);
        return undefined;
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
        checkTurnLimit(current);
        return undefined;
      }
      const reply = decodeReply(sent.reply, current);
      const proofs = reply.interaction;
      const exportSnapshot = createResultExport(
        reply,
        submission.top_k,
        new Date().toISOString(),
      );
      activeExport.current = exportSnapshot;
      current.version = reply.version;
      applyTurnTrace(current, reply.trace, turnTraceGeneration);
      setClock(
        `${reply.context_used.reference_date} · ${reply.context_used.timezone}`,
      );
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
          reportInteraction: proofs
            ? (action) => {
                if (session.current !== active)
                  return Promise.reject(new Error("interaction_session_ended"));
                return reportInteraction(
                  action,
                  active.token,
                  reply.version,
                  proofs,
                );
              }
            : undefined,
          expandedResults:
            edit?.op === "repeat" && reply.result.status === "ok",
          requestedTopK,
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
      checkTurnLimit(current);
    } catch (err) {
      // Expiry invalidates failed replies as well as successful ones.
      if (
        signal.aborted ||
        generation.current !== ownerGeneration ||
        session.current !== current
      )
        return undefined;
      const cause = err instanceof Error ? err.cause : undefined;
      const traceSource = err instanceof ApiError ? err : cause;
      if (current && traceSource instanceof ApiError)
        applyTurnTrace(current, traceSource.trace, turnTraceGeneration);
      if (isVerificationRequired(err) && accessInfo?.mode === "anonymous") {
        const conversation = messages.length > (retry ? 1 : 0);
        if (!conversation)
          setMessages((prev) =>
            prev.filter((message) =>
              retry ? message.role !== "user" : message.id !== attemptId,
            ),
          );
        requireVerification(
          conversation,
          edit ? undefined : text,
          !!edit,
          !replay,
        );
        return false;
      }
      const failure = classifySearchError(err, previousAccess.current);
      const maintenance = isPublicEntryMaintenance(err);
      if (maintenance && !edit) {
        maintenanceDraft.current = {
          text,
          topK: requestedTopK,
          freshSession: true,
        };
        setDraft(text);
      }
      if (failure.recovery === "reset") setMustReset(true);
      else if (!(
        err instanceof ApiError &&
        ["invalid_condition_edit", "invalid_search_anyway"].includes(err.code)
      ))
        setRetryQuery({
          text,
          topK: requestedTopK,
          edit,
          submission,
          recoveryAttempts,
        });
      const wait = busyRetryAfter(err);
      setRetryAt(wait === null ? null : Date.now() + wait * 1000);
      if (err instanceof ApiError && err.status === 410) recheckAccess();
      const recordingDeclined =
        !current &&
        err instanceof ApiError &&
        !!err.trace &&
        !err.trace.enabled &&
        err.trace.capture_status !== "disabled";
      if (recordingDeclined) setCaptureChoice(false);
      setNotice({
        message: recordingDeclined
          ? (m) => `${localize(failure.message, m)} ${m.traceDidNotStart}`
          : failure.message,
        tone: maintenance ? "info" : "error",
      });
    } finally {
      pendingTurn.current = null;
      busy.current = false;
      setWaiting(null);
      setRunning(false);
    }
    return undefined;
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
        () =>
          request<unknown>(
            "/api/overview",
            { version: target.version, locale },
            target.session.token,
            "POST",
            45_000,
          ),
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
    canRestartStoppedTurn: stoppedDraft.current !== null,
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
    accessMaintenance,
    accessInfo,
    verification,
    draft,
    retryVerification,
    confirmVerification,
    cancelVerification,
    canRetry: retryQuery !== null,
    maintenanceDraftText: maintenanceDraft.current?.text,
    retryAt: retryQuery !== null ? retryAt : null,
    retry: () => retryQuery && submit(retryQuery.text, retryQuery),
    reset,
    submit,
    searchAnyway: (query: string, token: string) =>
      submit(query, undefined, undefined, false, token),
    editConditions: (edit: ConditionEdit, label: LocalizedText) =>
      submit(label, undefined, edit),
    recheckAccess,
  };
}
