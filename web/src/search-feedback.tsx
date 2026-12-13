import { createContext, useContext, useRef, useState } from "react";
import type { ReactNode } from "react";
import type { ReportInteraction } from "./api";
import { useMessages } from "./locale";

type CardTarget = { dataset_id: string; rank: number };
type FeedbackAction =
  | { action: "helpful" | "not_helpful" }
  | ({ action: "not_relevant" } & CardTarget);
type FeedbackState = FeedbackAction["action"] | "pending" | "failed";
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
  const submitted = useRef(new Set<FeedbackTarget>());
  if (!report) return children;

  function update(target: FeedbackTarget, state: FeedbackState) {
    setStates((previous) => ({ ...previous, [target]: state }));
  }

  const send = report;
  async function submit(item: FeedbackAction) {
    const target = item.action === "not_relevant" ? item.rank : "answer";
    if (submitted.current.has(target)) return;
    submitted.current.add(target);
    update(target, "pending");
    try {
      await send(item);
      update(target, item.action);
    } catch {
      submitted.current.delete(target);
      update(target, "failed");
    }
  }

  return (
    <FeedbackContext.Provider value={{ states, submit }}>
      {children}
    </FeedbackContext.Provider>
  );
}

export function AnswerFeedback() {
  const messages = useMessages();
  const feedback = useContext(FeedbackContext);
  if (!feedback) return null;
  const state = feedback.states.answer;
  const sent = state === "helpful" || state === "not_helpful";

  return (
    <div
      className="answer-feedback"
      role="group"
      aria-label={messages.feedbackGroup}
    >
      <span>{messages.feedbackQuestion}</span>
      {(["helpful", "not_helpful"] as const).map((action) => (
        <button
          key={action}
          type="button"
          aria-pressed={state === action}
          aria-disabled={sent || state === "pending"}
          onClick={() => void feedback.submit({ action })}
        >
          {action === "helpful"
            ? messages.feedbackHelpful
            : messages.feedbackNotHelpful}
        </button>
      ))}
      <span role="status">
        {sent
          ? messages.feedbackThanks
          : state === "failed"
            ? messages.feedbackRetry
            : ""}
      </span>
    </div>
  );
}

export function CardFeedback({ dataset_id, rank }: CardTarget) {
  const messages = useMessages();
  const feedback = useContext(FeedbackContext);
  if (!feedback) return null;
  const state = feedback.states[rank];
  const sent = state === "not_relevant";

  return (
    <div className="card-feedback">
      <button
        type="button"
        aria-label={sent ? undefined : messages.feedbackReportIrrelevant}
        aria-disabled={sent || state === "pending"}
        onClick={() =>
          void feedback.submit({ action: "not_relevant", dataset_id, rank })
        }
      >
        {sent ? messages.feedbackReported : messages.feedbackIrrelevant}
      </button>
      <div role="status" className={state === "failed" ? undefined : "sr-only"}>
        {sent
          ? messages.feedbackReported
          : state === "failed"
            ? messages.feedbackRetry
            : ""}
      </div>
    </div>
  );
}
