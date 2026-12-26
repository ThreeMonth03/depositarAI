import { useEffect, useRef, useState } from "react";

import type { Session } from "../api/endpoints";
import { classifySearchError } from "../api/errors";
import type { TurnReconciliation } from "../api/turn";
import { readStoppedTurn } from "../api/turn";
import type { LocalizedText } from "../locale";
import type { Attempt } from "./attempt";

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
  fail: (message: LocalizedText) => void,
) {
  const pending = useRef<AbortController | null>(null);
  const [checking, setChecking] = useState<Attempt>();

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
    if (!attempt?.submission || !session || pending.current) return;
    const controller = new AbortController();
    pending.current = controller;
    setChecking(attempt);
    const started = generation();
    const isCurrent = () => owns(controller, session, started);
    try {
      const reply = await readStoppedTurn(
        session.token,
        attempt.submission,
        attempt.recoveryAttempts,
        isCurrent,
        controller.signal,
      );
      if (reply && isCurrent()) apply(attempt, session, reply);
    } catch (error) {
      if (isCurrent()) fail(classifySearchError(error).message);
    } finally {
      if (pending.current === controller) {
        pending.current = null;
        setChecking(undefined);
      }
    }
  }

  return { checking: !!attempt && checking === attempt, check };
}
