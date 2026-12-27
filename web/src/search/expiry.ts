import { useEffect, useEffectEvent, useRef, useState } from "react";

import { ApiError } from "../api/errors";
import { request } from "../api/http";
import limits from "../generated/limits";
import { isPublicExtensionReply } from "../generated/public-validators.mjs";
import type { useConversation } from "./conversation";
import { searchEnded, warningMs } from "./resume-after-reload";

const waitMs = 10_000;
type History = ReturnType<typeof useConversation>;
type Opened = NonNullable<ReturnType<History["current"]>>;

export type ExpiryWarning = {
  keep?: () => void;
  pending: boolean;
  failed: boolean;
  refused: boolean;
  extended: boolean;
};

function atCapacity(error: unknown) {
  return error instanceof ApiError && error.code === "session_capacity";
}

async function extend(opened: Opened, signal: AbortSignal) {
  const { session, extensions } = opened;
  if (extensions === undefined) throw new Error("invalid_session_response");
  let started = Date.now();
  const send = () =>
    request<unknown>(
      "/api/session",
      { extensions },
      session.token,
      "PATCH",
      waitMs,
      signal,
    );
  const value = await send().catch((error: unknown) => {
    // A lost response may follow a successful write. Replay the same count.
    if (error instanceof ApiError || signal.aborted) throw error;
    started = Date.now();
    return send();
  });
  if (!isPublicExtensionReply(value))
    throw new Error("invalid_session_response");
  const { expires_in, extensions: count } = value.extension;
  const remaining = Math.floor(expires_in * 1000);
  if (
    count !== extensions + 1 ||
    remaining > limits.searchMinutes * 60_000 + warningMs
  )
    throw new Error("invalid_session_response");
  const expiresAt = started + remaining;
  if (expiresAt <= opened.expiresAt)
    throw new Error("invalid_session_response");
  return { expiresAt, count };
}

function canExtend(opened: Opened, allowed: boolean, waiting?: Opened) {
  return (
    allowed &&
    waiting !== opened &&
    opened.extensions !== undefined &&
    opened.extensions < limits.searchExtensions
  );
}

/** All turns share one deadline. Only an acknowledged extension changes it. */
export function useSearchExpiry(
  history: History,
  reloading: boolean,
  allowed: boolean,
  expire: () => void,
  extending: (count?: number) => void,
): ExpiryWarning | undefined {
  const { opened } = history.conversation;
  const pending = useRef<{ opened: Opened; until: number } | null>(null);
  const [waiting, setWaiting] = useState<Opened>();
  const [failed, setFailed] = useState<Opened>();
  const [refused, setRefused] = useState<Opened>();
  const [extended, setExtended] = useState<Opened>();
  const deadline = reloading ? undefined : opened?.expiresAt;
  const [warnedAt, setWarnedAt] = useState<number>();
  const onExpiry = useEffectEvent((due: Opened) => {
    if (history.current() === due) expire();
  });

  function start(current: Opened) {
    if (history.current() !== current || pending.current?.opened === current)
      return;

    if (history.expired()) {
      expire();
      return;
    }
    void keep(current);
  }

  async function keep(current: Opened) {
    const until = Date.now() + waitMs;
    const signal = AbortSignal.timeout(waitMs);
    const requestInFlight = { opened: current, until };
    pending.current = requestInFlight;
    extending(current.extensions);
    setWaiting(current);
    setFailed(undefined);
    setRefused(undefined);
    try {
      const { expiresAt, count } = await extend(current, signal);
      if (history.current() !== current) return;
      if (Date.now() >= until) expire();
      else {
        history.extend(current, expiresAt, count);
        extending();
        setExtended(history.current() ?? undefined);
      }
    } catch (error) {
      if (history.current() !== current) return;
      if (searchEnded(error) || history.expired()) expire();
      else if (atCapacity(error)) {
        extending();
        setRefused(current);
      } else setFailed(current);
    } finally {
      if (pending.current === requestInFlight) {
        pending.current = null;
        setWaiting(undefined);
      }
    }
  }

  useEffect(() => {
    if (!opened || deadline === undefined) return undefined;
    let timer: ReturnType<typeof setTimeout>;
    let warned = false;

    const schedule = () => {
      clearTimeout(timer);
      const remaining = deadline - Date.now();
      if (remaining <= 0) {
        // A last-second click can be accepted before its reply gets back.
        // Keep the original deadline for actions while waiting for proof.
        const outstanding = pending.current;
        if (outstanding?.opened === opened && outstanding.until > Date.now()) {
          timer = setTimeout(schedule, outstanding.until - Date.now());
          return;
        }
        onExpiry(opened);
        return;
      }
      if (!warned && remaining <= warningMs) {
        warned = true;
        setWarnedAt(deadline);
      }
      timer = setTimeout(schedule, warned ? remaining : remaining - warningMs);
    };

    // A page that is being left keeps its search, so that a reload can say
    // why it has ended.
    const onVisibility = () => {
      if (!document.hidden) schedule();
    };

    // A sleeping computer advances the wall clock without running timers.
    schedule();
    document.addEventListener("visibilitychange", onVisibility);
    window.addEventListener("pageshow", schedule);
    window.addEventListener("focus", schedule);
    return () => {
      clearTimeout(timer);
      document.removeEventListener("visibilitychange", onVisibility);
      window.removeEventListener("pageshow", schedule);
      window.removeEventListener("focus", schedule);
    };
  }, [deadline, opened]);

  if (!opened || deadline === undefined) return undefined;
  const success = warnedAt !== deadline && extended === opened;
  if (warnedAt !== deadline && !success) return undefined;
  const pendingAction = success || !canExtend(opened, allowed, waiting);
  return {
    keep:
      opened.extensions !== undefined
        ? () => {
            if (!pendingAction) start(opened);
          }
        : undefined,
    pending: pendingAction,
    extended: success,
    refused: refused === opened,
    failed: failed === opened,
  };
}
