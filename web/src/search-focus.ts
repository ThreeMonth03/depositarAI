import { useEffect, useEffectEvent, useLayoutEffect, useRef } from "react";

import type { Control } from "./composer";
import { takeLinkedQuestion } from "./search/question-link";
import { MAX_QUERY_LENGTH, previousQuestion } from "./search/question-texts";
import type { SearchSession } from "./search/session";

export function useSearchFocus(
  composer: Control,
  draft: SearchSession["draft"],
  epoch: number,
  running: boolean,
  showHelp: boolean,
  replied: boolean,
  { alternate, swap }: Pick<SearchSession, "alternate" | "swap">,
) {
  const pending = useRef(false);
  const retry = useRef<HTMLButtonElement>(null);
  const restart = useRef<HTMLButtonElement>(null);
  const afterReset = useRef(false);
  const stopped = useRef(false);
  const editing = useRef(false);

  useLayoutEffect(() => {
    const box = composer.current;
    if (!box || !draft) return;
    const text = box.getText();
    if (!text || text === draft.clear) box.setText(draft.text);
  }, [composer, draft]);

  useLayoutEffect(() => {
    if (!afterReset.current) return;
    afterReset.current = false;
    composer.current?.focus();
  }, [composer, epoch]);

  function focusAfterFailure(wasEditing: boolean) {
    const fallback = wasEditing
      ? document.querySelector<HTMLElement>(".condition-tools")
      : composer.current;
    const button = retry.current?.disabled ? null : retry.current;
    (button ?? restart.current ?? fallback)?.focus();
  }

  const focusFallback = useEffectEvent((wasEditing: boolean) => {
    if (!replied && document.activeElement === document.body)
      focusAfterFailure(wasEditing);
  });

  useLayoutEffect(() => {
    if (running) {
      pending.current = true;
      return;
    }
    if (showHelp || !pending.current) return;
    pending.current = false;
    const wasEditing = editing.current;
    editing.current = false;
    if (stopped.current) {
      stopped.current = false;
      (restart.current ?? composer.current)?.focus();
      return;
    }
    focusFallback(wasEditing);
  }, [composer, running, showHelp, replied]);

  const linked = useRef<string | undefined>(undefined);
  const fillFromLink = useEffectEvent(() => {
    const question = takeLinkedQuestion(MAX_QUERY_LENGTH);
    const box = composer.current;
    if (!question || !box) return;
    if (box.getText() === question) return;
    // An untouched link leaves the draft behind the switch. An edit
    // becomes the newest draft, just as it does on submission.
    const untouched = box.getText() === linked.current;
    linked.current = question;
    if (alternate?.text === question) box.setText(swap());
    else if (alternate?.isDraft && untouched) box.setText(question);
    else box.setText(swap(previousQuestion({ text: question })));
  });

  useEffect(() => {
    fillFromLink();
    window.addEventListener("hashchange", fillFromLink);
    return () => {
      window.removeEventListener("hashchange", fillFromLink);
    };
  }, [composer]);

  return {
    retry,
    restart,
    expectReset() {
      afterReset.current = true;
    },
    expectStop() {
      stopped.current = true;
    },
    expectEdit() {
      editing.current = true;
    },
  };
}
