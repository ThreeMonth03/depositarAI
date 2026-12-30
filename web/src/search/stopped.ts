import { useEffect, useRef, useState } from "react";

import type { Session } from "../api/endpoints";
import type { TurnReconciliation } from "../api/turn";
import { readTurnReply } from "../api/turn";
import type { Attempt } from "./attempt";
import { withSearches } from "./resume-after-reload";

/** A read can run beside a reset. The reset wins as soon as it begins. */
export function useStoppedReply(
  attempt: Attempt | undefined,
  current: () => Session | undefined,
  generation: () => number,
  expired: () => boolean,
  apply: (
    attempt: Attempt,
    session: Session,
    reply: TurnReconciliation,
  ) => void,
  fail: (attempt: Attempt, error: unknown) => void,
) {
  const pending = useRef<AbortController | null>(null);
  const [checking, setChecking] = useState<Attempt>();
  const [isOffline, setOffline] = useState(false);

  function cancel() {
    pending.current?.abort();
    pending.current = null;
    setChecking(undefined);
  }

  useEffect(() => {
    return () => {
      pending.current?.abort();
      pending.current = null;
    };
  }, [attempt]);

  function owns(
    controller: AbortController,
    session: Session,
    started: number,
  ) {
    return (
      pending.current === controller &&
      current() === session &&
      generation() === started &&
      !expired()
    );
  }

  async function check() {
    const session = current();
    if (!attempt?.lookup || !session || pending.current) return;
    const controller = new AbortController();
    pending.current = controller;
    setChecking(attempt);
    const started = generation();
    const isCurrent = () => owns(controller, session, started);
    try {
      const reply = await withSearches(
        await readTurnReply(
          session.token,
          attempt.lookup,
          isCurrent,
          controller.signal,
          (wait) => {
            setOffline(wait?.kind === "reconnect");
          },
        ),
        session.token,
        controller.signal,
      );
      if (reply && isCurrent()) apply(attempt, session, reply);
    } catch (error) {
      if (isCurrent()) fail(attempt, error);
    } finally {
      if (pending.current === controller) {
        pending.current = null;
        setChecking(undefined);
      }
    }
  }

  return {
    checking: !!attempt && checking === attempt,
    isOffline,
    check,
    cancel,
  };
}
