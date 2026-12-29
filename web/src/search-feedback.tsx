import type { ReactNode } from "react";
import { createContext, useContext, useRef, useState } from "react";

import type { ReportInteraction } from "./api/endpoints";
import { useMessages } from "./locale";

type CardTarget = { dataset_id: string; rank: number };
type FeedbackAction =
  | { action: "helpful" | "not_helpful" }
  | ({ action: "not_relevant" } & CardTarget);
type FeedbackState = {
  action?: FeedbackAction["action"];
  status: "pending" | "saved" | "failed";
};
type FeedbackTarget = "answer" | number;

const FeedbackContext = createContext<{
  states: Partial<Record<FeedbackTarget, FeedbackState>>;
  submit: (item: FeedbackAction) => Promise<void>;
} | null>(null);

export function FeedbackProvider({
  report,
  children,
}: {
  report?: ReportInteraction;
  children: ReactNode;
}) {
  const [states, setStates] = useState<
    Partial<Record<FeedbackTarget, FeedbackState>>
  >({});
  const submitted = useRef(new Map<FeedbackTarget, FeedbackState>());
  if (!report) return <>{children}</>;

  function update(target: FeedbackTarget, state: FeedbackState) {
    submitted.current.set(target, state);
    setStates((previous) => ({ ...previous, [target]: state }));
  }

  const send = report;
  async function submit(item: FeedbackAction) {
    const target = item.action === "not_relevant" ? item.rank : "answer";
    const previous = submitted.current.get(target);
    if (previous?.status === "pending" || previous?.action === item.action)
      return;
    update(target, { action: previous?.action, status: "pending" });
    try {
      await send(item);
      update(target, { action: item.action, status: "saved" });
    } catch {
      update(target, { action: previous?.action, status: "failed" });
    }
  }

  return (
    <FeedbackContext.Provider value={{ states, submit }}>
      {children}
    </FeedbackContext.Provider>
  );
}

export function AnswerFeedback({ asks = true }: { asks?: boolean }) {
  const messages = useMessages();
  const feedback = useContext(FeedbackContext);
  if (!feedback) return null;
  const state = feedback.states.answer;
  const status =
    state?.status === "saved"
      ? messages.feedbackThanks
      : state?.status === "failed"
        ? messages.feedbackRetry
        : "";

  return (
    <div
      className="answer-feedback"
      role="group"
      aria-label={messages.feedbackQuestion}
    >
      {/* In the summary, its two answers say enough. */}
      {asks && <span aria-hidden="true">{messages.feedbackQuestion}</span>}
      {(["helpful", "not_helpful"] as const).map((action) => (
        <button
          key={action}
          type="button"
          className="text-action"
          aria-pressed={state?.action === action}
          aria-disabled={
            state?.action === action || state?.status === "pending"
          }
          onClick={() => void feedback.submit({ action })}
        >
          {state?.action === action && <span aria-hidden="true">✓ </span>}
          {action === "helpful"
            ? messages.feedbackHelpful
            : messages.feedbackNotHelpful}
        </button>
      ))}
      {/* It comes last, so that the buttons stay under the pointer. */}
      <span role="status">{status}</span>
    </div>
  );
}

export function CardFeedback({ dataset_id, rank }: CardTarget) {
  const messages = useMessages();
  const feedback = useContext(FeedbackContext);
  if (!feedback) return null;
  const state = feedback.states[rank];
  const sent = state?.action === "not_relevant";
  const failed = state?.status === "failed";

  return (
    <>
      <button
        type="button"
        className="text-action"
        aria-disabled={sent || state?.status === "pending"}
        onClick={() =>
          void feedback.submit({ action: "not_relevant", dataset_id, rank })
        }
      >
        {sent && <span aria-hidden="true">✓ </span>}
        {sent ? messages.feedbackReported : messages.feedbackIrrelevant}
      </button>
      <span role="status" className={failed ? undefined : "sr-only"}>
        {sent && messages.feedbackReported}
        {failed && messages.feedbackRetry}
      </span>
    </>
  );
}
