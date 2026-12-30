import type { useAccess } from "./access";
import type { SearchMessage } from "./messages";
import type { Handle } from "./resume-after-reload";
import type { Notice } from "./session-notices";

/** What the arrow and Enter do with the question in the box. A visitor can
 * type in each of these states.
 */
export type Sending =
  | "now"
  // The question stays, and the visitor waits.
  | "running"
  | "busy"
  // The question stays, and the visitor decides. A new search takes the
  // answers away, and a check of the browser leaves the page.
  | "choose"
  | "verify"
  // The question stays, and the page does this. The search can be another one
  // after it, so the visitor sends again.
  | "load"
  | "look up"
  | "withdraw"
  // The question goes out after this.
  | "queued"
  | "recheck"
  | "restart";

/** The question that the visitor sent while it couldn't go out. */
export type Pressed = { question: string; goesOut: boolean };

export const queuedQuestion = (pressed?: Pressed) =>
  pressed?.goesOut ? pressed.question : undefined;

export const goesOutLater = (sending: Sending) =>
  ["queued", "recheck", "restart"].includes(sending);

/** Whether the arrow does something now. */
export const canPress = (sending: Sending) =>
  !["running", "busy", "queued"].includes(sending);

/** "Edit" would take the place of a question that runs or waits. */
export const isOnItsWay = (sending: Sending, ...waiting: unknown[]) =>
  sending === "running" || waiting.some(Boolean);

/** Whether the notice about the access says that the question wasn't sent. */
export const saysInAccess = ({
  sending,
  access,
}: {
  sending: Sending;
  access: { verification: unknown };
}) => !!access.verification || ["verify", "recheck"].includes(sending);

export function sendingState({
  isTurn,
  isLoading,
  isLookingUp,
  isConfirming,
  access: { status, verification },
  reload,
  reset,
  messages,
  trace,
}: {
  isTurn: boolean;
  isLoading: boolean;
  isLookingUp: boolean;
  /** The site says first if the search is still open. */
  isConfirming: boolean;
  access: Pick<
    ReturnType<typeof useAccess>["access"],
    "status" | "verification"
  >;
  reload?: Handle;
  reset: Notice["reset"];
  messages: readonly SearchMessage[];
  trace: { isWithdrawing: boolean; isBlocked: boolean };
}): Sending {
  const isChecking = status === "checking";
  const phase = verification?.phase;
  const hasAnswer = messages.some(
    ({ result, savedSearch }) => !!savedSearch || !!result,
  );
  const states: [Sending, unknown][] = [
    ["running", isTurn],
    ["busy", isLoading || isLookingUp || isConfirming],
    ["busy", trace.isWithdrawing],
    ["busy", reload && isChecking],
    ["busy", phase === "automatic" || phase === "leaving"],
    ["verify", status === "verify"],
    ["load", reload],
    ["look up", reset?.lookup],
    ["choose", reset && hasAnswer],
    ["restart", reset],
    ["queued", isChecking],
    ["recheck", status !== "ready"],
    ["withdraw", trace.isBlocked],
  ];
  return states.find(([, applies]) => applies)?.[0] ?? "now";
}
