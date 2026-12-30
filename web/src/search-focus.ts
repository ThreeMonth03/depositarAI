import type { ReactNode } from "react";
import {
  Component,
  useEffect,
  useEffectEvent,
  useLayoutEffect,
  useRef,
} from "react";

import type { Control } from "./composer";
import { takeLinkedQuestion } from "./search/question-link";
import { MAX_QUERY_LENGTH, previousQuestion } from "./search/question-texts";
import type { SearchSession } from "./search/session";

type KeepFocusProps = { epoch: number; composer: Control; children: ReactNode };

/**
 * Focus the search box if the end of a search takes the focused element away.
 * A layout effect would only see that nothing has the focus any more.
 */
export class KeepFocus extends Component<KeepFocusProps> {
  getSnapshotBeforeUpdate({ epoch }: KeepFocusProps) {
    return epoch === this.props.epoch ? null : document.activeElement;
  }

  componentDidUpdate(
    _props: unknown,
    _state: unknown,
    focused: Element | null,
  ) {
    if (focused && !focused.isConnected) this.props.composer.current?.focus();
  }

  render() {
    return this.props.children;
  }
}

export function useSearchFocus(
  search: SearchSession,
  composer: Control,
  showHelp: boolean,
  replied: boolean,
) {
  const { draft, epoch, isRunning: running, alternate, swap } = search;
  const { pressed, sending } = search;
  const pending = useRef(false);
  const retry = useRef<HTMLButtonElement>(null);
  const restart = useRef<HTMLButtonElement>(null);
  const line = useRef<HTMLParagraphElement>(null);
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

  useLayoutEffect(() => {
    if (!pressed || pressed.goesOut) return;
    if (sending === "choose") line.current?.focus({ preventScroll: true });
    line.current?.parentElement?.scrollIntoView({ block: "nearest" });
  }, [pressed, sending]);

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
    line,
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
