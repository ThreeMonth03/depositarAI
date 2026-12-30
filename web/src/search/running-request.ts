import { useEffect, useRef, useState } from "react";

import type { Session } from "../api/endpoints";
import type { TurnWait } from "../api/turn";
import type { Attempt } from "./attempt";

export type Turn = {
  kind: "turn";
  controller: AbortController;
  attempt: Attempt;
  opening?: Promise<Session & { expiresAt: number }>;
};

type Operation = { kind: "resume"; controller: AbortController } | Turn;

type RunningRequest = {
  operation: Operation;
  waiting: TurnWait | null;
};

/** A single foreground request owns the controls until it finishes or leaves. */
export function useRunningRequest() {
  const owner = useRef<RunningRequest | null>(null);
  const [runningRequest, setRunningRequest] = useState<RunningRequest | null>(
    null,
  );

  useEffect(
    () => () => {
      owner.current?.operation.controller.abort();
      owner.current = null;
    },
    [],
  );

  function publish(next: RunningRequest | null) {
    owner.current = next;
    setRunningRequest(next);
  }

  function begin(operation: Operation, waiting: TurnWait | null = null) {
    publish({ operation, waiting });
  }

  function owns(operation: Operation) {
    return owner.current?.operation === operation;
  }

  function finish(operation: Operation) {
    if (owns(operation)) publish(null);
  }

  function cancel() {
    const operation = owner.current?.operation;
    if (!operation) return;
    finish(operation);
    operation.controller.abort();
  }

  // Keep an outstanding POST alive for its token. A busy wait has no
  // request in flight, so cancel its timer before it can send again.
  function retire() {
    const pending = owner.current;
    const turn = pending?.operation;
    if (turn?.kind === "turn" && turn.opening && !pending?.waiting) {
      finish(turn);
      return turn.opening;
    }
    cancel();
    return undefined;
  }

  function wait(operation: Operation, waiting: TurnWait | null) {
    if (owns(operation)) publish({ operation, waiting });
  }

  return {
    runningRequest,
    isRunning: !!runningRequest,
    drafting: runningRequest?.operation.kind === "turn",
    current: () => owner.current?.operation,
    begin,
    owns,
    finish,
    cancel,
    retire,
    wait,
  };
}
