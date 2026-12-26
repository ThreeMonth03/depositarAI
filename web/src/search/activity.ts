import { useEffect, useRef, useState } from "react";

import type { TurnWait } from "../api/turn";
import type { Attempt } from "./attempt";

export type Turn = {
  kind: "turn";
  controller: AbortController;
  attempt: Attempt;
};

type Operation =
  | { kind: "resume"; controller: AbortController }
  | { kind: "reset"; controller: AbortController }
  | Turn;

type Activity = {
  operation: Operation;
  waiting: TurnWait | null;
  expired: boolean;
};

/** A single foreground request owns the controls until it finishes or leaves. */
export function useActivity() {
  const owner = useRef<Activity | null>(null);
  const [activity, setActivity] = useState<Activity | null>(null);

  useEffect(
    () => () => {
      owner.current?.operation.controller.abort();
      owner.current = null;
    },
    [],
  );

  function publish(next: Activity | null) {
    owner.current = next;
    setActivity(next);
  }

  function begin(operation: Operation) {
    publish({ operation, waiting: null, expired: false });
  }

  function owns(operation: Operation) {
    return owner.current?.operation === operation && !owner.current.expired;
  }

  function finish(operation: Operation) {
    if (owner.current?.operation === operation) publish(null);
  }

  function cancel() {
    const operation = owner.current?.operation;
    if (!operation) return;
    finish(operation);
    operation.controller.abort();
  }

  function expire() {
    const operation = owner.current?.operation;
    if (operation?.kind !== "turn") {
      cancel();
      return;
    }
    // Keep the input locked until the outstanding turn settles. Its answer
    // and any further progress reports have lost their session.
    publish({ operation, waiting: null, expired: true });
  }

  function wait(operation: Operation, waiting: TurnWait | null) {
    if (owns(operation)) publish({ operation, waiting, expired: false });
  }

  return {
    activity,
    drafting: activity?.operation.kind === "turn" && !activity.expired,
    current: () => owner.current?.operation,
    begin,
    owns,
    finish,
    cancel,
    expire,
    wait,
  };
}
