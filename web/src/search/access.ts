import {
  useCallback,
  useEffect,
  useEffectEvent,
  useLayoutEffect,
  useRef,
  useState,
} from "react";

import { retryWhileBusy } from "../api/busy-retry";
import type { Access } from "../api/endpoints";
import { requestAccess } from "../api/endpoints";
import {
  isPublicEntryMaintenance,
  isVerificationRequired,
  maintenanceMessage,
} from "../api/errors";
import type { LocalizedText } from "../locale";
import { setSite } from "../locale";
import { siteFeaturesOf } from "../site-features";
import type { QuestionBox } from "./question-box";
import type { PendingQuery } from "./verification";
import {
  canAutomaticallyVerify,
  canReplay,
  claimReplay,
  clearVerificationText,
  returnedFromVerification,
  startVerification,
  takeVerificationText,
  updateVerificationText,
} from "./verification";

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
  capture?: boolean;
  agent?: string;
};

/** Find out whether this browser may search, and send a guest to the check. */
export function useAccess({
  showHelp,
  boxText,
  box,
  sendWhenReady,
  hasConversation,
  endSearch,
  onReady,
  resend,
}: {
  showHelp: boolean;
  boxText: () => string | undefined;
  box: QuestionBox;
  sendWhenReady: string | undefined;
  hasConversation: boolean;
  endSearch: (error?: LocalizedText, returning?: boolean) => void;
  onReady: () => void;
  resend: (pending: PendingQuery) => void;
}) {
  const [status, setStatus] = useState<AccessStatus>("checking");
  const [waiting, setWaiting] = useState<AbortController | null>(null);
  const [maintenance, setMaintenance] = useState<LocalizedText>("");
  const [info, setInfo] = useState<Access | null>(null);
  const mode = info?.mode;
  const [verification, setVerification] = useState<Verification | null>(null);
  const [requests, setRequests] = useState(0);
  const latestRequest = useRef(0);
  const previous = useRef<Access | null>(null);
  const timer = useRef<number | null>(null);
  // Only the question still waiting for its permit may be replayed.
  const returning = useRef<PendingQuery | null>(null);

  const recheck = useCallback(() => {
    returning.current = null;
    setWaiting(null);
    setStatus("checking");
    setRequests(++latestRequest.current);
  }, []);
  const endCurrentSearch = useEffectEvent(endSearch);
  const ready = useEffectEvent(onReady);
  const resendQuery = useEffectEvent(resend);
  const verifyAccess = useEffectEvent(() => {
    requireCheck({
      interrupted: hasConversation,
      query: sendWhenReady === boxText() ? sendWhenReady?.trim() : undefined,
      agent: box.agent,
    });
  });
  const verifyAutomatically = useEffectEvent((attempt: Verification) => {
    timer.current = null;
    if (location.pathname === "/") leaveForCheck(attempt, true);
  });

  useEffect(
    () => () => {
      returning.current = null;
    },
    [],
  );

  useEffect(() => {
    const controller = new AbortController();
    const isCurrent = () =>
      !controller.signal.aborted && requests === latestRequest.current;
    retryWhileBusy(requestAccess, {
      isCurrent,
      onWait(wait) {
        setWaiting(wait ? controller : null);
      },
      signal: controller.signal,
      getRetryAfter: () => null,
    })
      .then((value) => {
        if (!value || !isCurrent()) return;
        setSite(value.site, siteFeaturesOf(value.trace_policy).literal_search);
        const before = previous.current;
        if (
          before &&
          (before.mode !== value.mode ||
            before.principal.kind !== value.principal.kind ||
            before.principal.id !== value.principal.id)
        )
          endCurrentSearch((m) => m.identityChanged);
        else ready();
        previous.current = value;
        setInfo(value);
        setStatus("ready");
      })
      .catch((err: unknown) => {
        if (!isCurrent()) return;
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
      controller.abort();
    };
  }, [requests]);

  useEffect(() => {
    const restored = (event: PageTransitionEvent) => {
      if (!event.persisted) return;
      // Recheck the identity before reusing a restored page.
      endCurrentSearch(undefined, true);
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

  // On a slow line the check can take seconds to replace the page.
  const isLeaving = verification?.phase === "leaving";
  const saveTyped = useEffectEvent(() => {
    updateVerificationText(textsOfBox(), box.besides);
  });
  useEffect(() => {
    if (!isLeaving) return undefined;
    const save = () => {
      saveTyped();
    };
    window.addEventListener("pagehide", save);
    return () => {
      window.removeEventListener("pagehide", save);
    };
  }, [isLeaving]);

  const canRestore = !showHelp && status !== "checking";
  const restore = useEffectEvent(() => {
    const pending = takeVerificationText();
    if (!pending || mode === "private") return;
    const redirected = returnedFromVerification();
    const keepDraft = () => {
      const { agent } = pending;
      if ("draft" in pending)
        box.show({ text: pending.draft, agent }, pending.behind ?? null);
      else box.put({ text: pending.query, agent }, pending.followUp);
      if (status === "verify" || !redirected)
        setVerification({
          phase: "required",
          interrupted: false,
          condition: false,
        });
    };
    if ("draft" in pending) {
      const { draft: text, agent, behind } = pending;
      if (boxText() === undefined) keepDraft();
      else box.keepSaved({ text, agent }, behind);
      return;
    }
    if (
      status !== "ready" ||
      mode !== "anonymous" ||
      !redirected ||
      !canReplay(pending)
    ) {
      keepDraft();
      return;
    }
    returning.current = pending;
    if (sendWhenReady) return;
    void claimReplay(pending).then((claimed) => {
      if (returning.current !== pending) return;
      returning.current = null;
      if (claimed && location.pathname === "/" && canReplay(pending)) {
        resendQuery(pending);
      } else keepDraft();
    });
  });
  useLayoutEffect(() => {
    if (canRestore && requests === latestRequest.current) restore();
  }, [status, mode, canRestore, requests]);

  function textsOfBox() {
    const { text: draft, agent } = box.read();
    const behind = box.alternate ?? undefined;
    return draft || behind ? { draft, agent, behind } : null;
  }

  function leaveForCheck(
    attempt: Verification,
    automatic: boolean,
    draft = textsOfBox(),
  ) {
    const { query, capture, agent } = attempt;
    // Somebody who edited the question before the page leaves doesn't want the
    // old words sent.
    const text =
      query && box.shows({ text: query, agent })
        ? {
            query,
            capture,
            agent,
            followUp: box.besides({ text: query, agent }),
          }
        : draft;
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
      leaveForCheck({ ...verification, query: undefined }, false, null);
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

  /** A newer search takes the place of the replay and keeps its question. */
  function dismiss() {
    setVerification(null);
    const pending = returning.current;
    returning.current = null;
    if (pending) return { text: pending.query, agent: pending.agent };
    return undefined;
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
      stop:
        waiting &&
        (() => {
          waiting.abort();
          setWaiting(null);
          setStatus("unavailable");
        }),
      maintenance,
      info,
      verification,
      recheck,
      retryVerification,
      confirmVerification,
      cancelVerification,
    },
    // What a search does to the check.
    check: { require: requireCheck, dismiss, end },
  };
}
