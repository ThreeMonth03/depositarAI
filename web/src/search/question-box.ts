import { useRef, useState } from "react";

import type { Alternate, Question } from "./question-texts";
import {
  agentOf,
  isSameQuestion,
  previousQuestion,
  unsentText,
} from "./question-texts";

type Texts = {
  // Whom the question in the box goes to.
  agent?: string;
  // What the page puts into an empty box, or in the place of `clear`.
  draft?: { text: string; clear?: string };
  isFilled: boolean;
  alternate: Alternate | null;
  // The newest question without an answer. It isn't back in the box while the
  // page shows it as a message. After a filter it isn't the newest attempt.
  unanswered?: Question & { isBack: boolean; isNewest: boolean };
};

const noTexts: Texts = { isFilled: false, alternate: null };

/** Own the text in the box, the one behind the switch, and the question that
 * waits for its answer, each together with its agent.
 */
export function useQuestionBox(readBox: () => string | undefined) {
  const [texts, setTexts] = useState(noTexts);
  // An answer can come before the next render. It needs the texts of now.
  const latest = useRef(texts);

  function change(next: Partial<Texts>) {
    latest.current = { ...latest.current, ...next };
    setTexts(latest.current);
  }

  function read(): Question {
    return { text: readBox() ?? "", agent: latest.current.agent };
  }

  function show(box: Question, alternate: Alternate | null, clear?: string) {
    change({
      agent: agentOf(box.agent),
      draft: box.text || clear ? { text: box.text, clear } : undefined,
      isFilled: !!box.text,
      alternate,
    });
  }

  /** A new search has a new box, so its text has to go there again. */
  function showAgain(clear?: string) {
    show(read(), latest.current.alternate, clear);
  }

  function readOr(followUp?: Question) {
    const box = read();
    return box.text ? box : (followUp ?? box);
  }

  /** Put a question into the box, or behind what somebody typed there. */
  function place(question: Question, followUp?: Question) {
    const { alternate } = latest.current;
    const draft = unsentText(readOr(followUp), alternate, question);
    if (draft) show(draft, previousQuestion(question));
    else show(question, null);
  }

  /** Place a text that only the visitor sends. */
  function put(question: Question, followUp?: Question) {
    change({ unanswered: undefined });
    place(question, followUp);
  }

  /** Somebody typed before the page could show the saved text. */
  function keepSaved(saved: Question, behind: Alternate | null = null) {
    const box = read();
    const unsent = unsentText(saved, behind, box);
    if (unsent && !latest.current.alternate)
      show(box, { ...unsent, isDraft: true });
  }

  /** The page doesn't show the unanswered question as a message any more. */
  function putBack() {
    const { unanswered } = latest.current;
    if (!unanswered || unanswered.isBack) {
      showAgain();
      return;
    }
    change({ unanswered: { ...unanswered, isBack: true } });
    place(unanswered);
  }

  /** The question is on its way. Other unsent text stays. */
  function send(
    { text, agent }: Question,
    isFromBox = false,
    followUp?: Question,
    waiting?: Question,
  ) {
    const question = { text, agent };
    const previous =
      waiting && !isSameQuestion(waiting, question)
        ? { ...waiting, isDraft: true }
        : latest.current.alternate;
    const typed = isFromBox ? { text: "" } : readOr(followUp);
    const draft = unsentText(typed, previous, question);
    show(draft ?? { text: "", agent }, null, text);
    change({ unanswered: { ...question, isBack: false, isNewest: true } });
  }

  function sendFilter() {
    const { unanswered } = latest.current;
    if (unanswered) change({ unanswered: { ...unanswered, isNewest: false } });
  }

  /** Remove the copy of the answered question if nobody edited it. */
  function answer() {
    const { unanswered, alternate } = latest.current;
    if (!unanswered?.isNewest) {
      showAgain();
      return;
    }
    const box = read();
    const isCopy = (question: Question | null) =>
      !!question && unanswered.isBack && isSameQuestion(question, unanswered);
    change({ unanswered: undefined });
    if (isCopy(box)) show(alternate ?? { ...box, text: "" }, null, box.text);
    else show(box, isCopy(alternate) ? null : alternate);
  }

  function forget() {
    latest.current = noTexts;
    setTexts(noTexts);
  }

  function swap(next = latest.current.alternate) {
    const box = read();
    if (!next || isSameQuestion(next, box)) return box.text;
    const { agent, isDraft, original } = next;
    change({
      agent: agentOf(agent),
      // Without an original, neither of the two texts was sent.
      alternate: box.text
        ? { ...box, isDraft: !isDraft || !original, original }
        : null,
    });
    return next.text;
  }

  /** Whether the page still shows this question, in the same words. */
  function shows(question: Question) {
    const { unanswered, alternate } = latest.current;
    return (
      unanswered?.isBack === false ||
      isSameQuestion(read(), question) ||
      (!!alternate && isSameQuestion(alternate, question))
    );
  }

  /** What stays in the box beside a question that is sent after a check. */
  function besides(question: Question) {
    return unsentText(read(), latest.current.alternate, question);
  }

  const { agent, draft, alternate, isFilled, unanswered } = texts;
  return {
    agent,
    draft,
    alternate,
    // Whether a new search can keep a text.
    hasText: isFilled || !!alternate || unanswered?.isBack === false,
    isFilled: () => latest.current.isFilled,
    setFilled: (value: boolean) => {
      if (value !== latest.current.isFilled) change({ isFilled: value });
    },
    setAgent: (value?: string) => {
      change({ agent: value });
    },
    read,
    show,
    showAgain,
    put,
    keepSaved,
    putBack,
    send,
    sendFilter,
    answer,
    forget,
    swap,
    shows,
    besides,
  };
}

export type QuestionBox = ReturnType<typeof useQuestionBox>;
