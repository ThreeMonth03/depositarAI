import { useEffect, useEffectEvent, useRef, useState } from "react";

import { ApiError } from "../api/errors";
import { request } from "../api/http";
import limits from "../generated/limits";
import { isPublicExtensionReply } from "../generated/public-validators.mjs";
import type { useConversation } from "./conversation";
import {
  type Handle,
  longestMs,
  type ResumedSearch,
  resumeSearch,
  searchEnded,
  warningMs,
} from "./resume-after-reload";

const waitMs = 10_000;
type History = ReturnType<typeof useConversation>;
type Opened = NonNullable<ReturnType<History["current"]>>;

export type ExpiryWarning = {
  keep?: () => void;
  pending: boolean;
  failed: boolean;
  refused: boolean;
  extended: boolean;
  exhausted: boolean;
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
  if (count !== extensions + 1 || remaining > longestMs)
    throw new Error("invalid_session_response");
  const expiresAt = started + remaining;
  if (expiresAt <= opened.expiresAt)
    throw new Error("invalid_session_response");
  return { expiresAt, count };
}

function extensionState(opened: Opened, allowed: boolean, waiting?: Opened) {
  const { extensions } = opened;
  const exhausted =
    extensions !== undefined && extensions >= limits.searchExtensions;
  return {
    exhausted,
    pending:
      !allowed || waiting === opened || extensions === undefined || exhausted,
  };
}

/**
 * Ask the website whether a search that is due has ended. Another tab can have
 * extended it or asked the next question.
 */
export function useDeadlineCheck(
  history: History,
  reloading: boolean,
  on: {
    ended: () => void;
    changed: (saved: ResumedSearch) => void;
    failed: (handle: Handle, error: unknown) => void;
  },
) {
  const { opened } = history.conversation;
  const checking = useRef<{
    holdsQuestion: boolean;
    controller: AbortController;
    done: Promise<boolean>;
  } | null>(null);
  const [isHolding, setHolding] = useState(false);
  useEffect(
    () => () => checking.current?.controller.abort(),
    [opened, reloading],
  );

  async function confirm(current: Opened, { signal }: AbortController) {
    const { session, expiresAt } = current;
    const handle = { token: session.token, expiresAt };
    const owns = () => history.current() === current && !signal.aborted;
    try {
      const saved = await resumeSearch(handle, signal);
      if (!owns()) return false;
      if (saved?.session.version === session.version) {
        const { recording } = history;
        history.extend(current, saved.expiresAt, saved.extensions);
        recording.update(session, saved.session.trace, recording.generation());
        return true;
      }
      if (saved) on.changed(saved);
      else on.ended();
    } catch (error) {
      if (!owns()) return false;
      if (searchEnded(error)) on.ended();
      else on.failed(handle, error);
    }
    return false;
  }

  return {
    /** Whether the search goes on. A question can wait for the answer. */
    async check(holdsQuestion = false) {
      const current = history.current();
      if (!current || reloading) return false;
      if (holdsQuestion) setHolding(true);
      if (checking.current) {
        if (holdsQuestion) checking.current.holdsQuestion = true;
        return checking.current.done;
      }
      const controller = new AbortController();
      const done = confirm(current, controller).finally(() => {
        if (checking.current?.controller !== controller) return;
        checking.current = null;
        setHolding(false);
      });
      checking.current = { controller, done, holdsQuestion };
      return done;
    },
    isHolding,
    // A second question can come before the next render.
    isHoldingQuestion: () => !!checking.current?.holdsQuestion,
    cancel() {
      checking.current?.controller.abort();
      checking.current = null;
      setHolding(false);
    },
  };
}

/** All turns share one deadline. A visible tab checks it once when due. */
export function useSearchExpiry(
  history: History,
  reloading: boolean,
  allowed: boolean,
  expire: () => void,
  check: () => void,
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
    if (history.current() === due) check();
  });

  function start(current: Opened) {
    if (history.current() !== current || pending.current?.opened === current)
      return;

    if (history.expired()) {
      check();
      return;
    }
    void keep(current);
  }

  async function keep(current: Opened) {
    const until = Date.now() + waitMs;
    const signal = AbortSignal.timeout(waitMs);
    const requestInFlight = { opened: current, until };
    pending.current = requestInFlight;
    setWaiting(current);
    setFailed(undefined);
    setRefused(undefined);
    try {
      const { expiresAt, count } = await extend(current, signal);
      if (history.current() !== current) return;
      if (Date.now() >= until) check();
      else {
        history.extend(current, expiresAt, count);
        setExtended(history.current() ?? undefined);
      }
    } catch (error) {
      if (history.current() !== current) return;
      if (searchEnded(error)) expire();
      else if (history.expired()) check();
      else if (atCapacity(error)) {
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
      if (document.hidden) return;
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

    // A sleeping computer advances the wall clock without running timers.
    schedule();
    document.addEventListener("visibilitychange", schedule);
    window.addEventListener("pageshow", schedule);
    window.addEventListener("focus", schedule);
    return () => {
      clearTimeout(timer);
      document.removeEventListener("visibilitychange", schedule);
      window.removeEventListener("pageshow", schedule);
      window.removeEventListener("focus", schedule);
    };
  }, [deadline, opened]);

  if (!opened || deadline === undefined) return undefined;
  const success = warnedAt !== deadline && extended === opened;
  if (warnedAt !== deadline && !success) return undefined;
  const state = extensionState(opened, allowed && !success, waiting);
  return {
    ...state,
    keep:
      opened.extensions !== undefined
        ? () => {
            if (!state.pending) start(opened);
          }
        : undefined,
    extended: success,
    refused: refused === opened,
    failed: failed === opened,
  };
}
