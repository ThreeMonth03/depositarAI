import { createContext, useContext, useRef, useState } from "react";
import type { ReactNode } from "react";
import type { ReportInteraction } from "./api";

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

const retryMessage = "回饋未送出，請再試一次。";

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

const answerLabels = {
  helpful: "有幫助",
  not_helpful: "沒幫助",
} as const;

export function AnswerFeedback() {
  const feedback = useContext(FeedbackContext);
  if (!feedback) return null;
  const state = feedback.states.answer;
  const sent = state === "helpful" || state === "not_helpful";

  return (
    <div className="answer-feedback" role="group" aria-label="回答回饋">
      <span>這次結果有幫助嗎？</span>
      {(["helpful", "not_helpful"] as const).map((action) => (
        <button
          key={action}
          type="button"
          aria-pressed={state === action}
          aria-disabled={sent || state === "pending"}
          onClick={() => void feedback.submit({ action })}
        >
          {answerLabels[action]}
        </button>
      ))}
      <span role="status">
        {sent ? "謝謝回饋" : state === "failed" ? retryMessage : ""}
      </span>
    </div>
  );
}

export function CardFeedback({ dataset_id, rank }: CardTarget) {
  const feedback = useContext(FeedbackContext);
  if (!feedback) return null;
  const state = feedback.states[rank];
  const sent = state === "not_relevant";

  return (
    <div className="card-feedback">
      <button
        type="button"
        aria-label={sent ? undefined : "回報這筆不相關"}
        aria-disabled={sent || state === "pending"}
        onClick={() =>
          void feedback.submit({ action: "not_relevant", dataset_id, rank })
        }
      >
        {sent ? "已回報" : "不相關"}
      </button>
      <div role="status" className={state === "failed" ? undefined : "sr-only"}>
        {sent ? "已回報" : state === "failed" ? retryMessage : ""}
      </div>
    </div>
  );
}
