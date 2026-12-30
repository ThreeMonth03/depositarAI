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
import type { Pressed } from "./search/sending";
import { canPress, saysInAccess } from "./search/sending";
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

/** Show the notice about an unsent question with its buttons. The box can cover
 * them, and is as high as its text.
 */
function showAboveBox(isInAccess: boolean, line: HTMLElement | null) {
  const notice = isInAccess
    ? document.querySelector(".access-unavailable")
    : line?.parentElement;
  const box = document.querySelector(".composer-area");
  if (!notice || !box) return;
  const gap = 12;
  const { top, bottom } = notice.getBoundingClientRect();
  const end = Math.min(box.getBoundingClientRect().top, window.innerHeight);
  const hidden = bottom + gap - end;
  if (hidden > 0) window.scrollBy(0, hidden);
  else if (top < gap) window.scrollBy(0, top - gap);
}

export function useSearchFocus(
  search: SearchSession,
  composer: Control,
  showHelp: boolean,
  replied: boolean,
) {
  const { draft, epoch, isRunning: running, alternate, swap } = search;
  const { pressed, sending, notice } = search;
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

  // Enter shows the notice. The progress above it, its text and its buttons can
  // change until the step of Enter is over. Each time, it stays above the box,
  // unless the visitor has scrolled. A later change moves nothing.
  const shown = useRef<{ unsent?: Pressed; at?: number }>({});
  const isInAccess = saysInAccess(search);
  // A question that goes out later has a notice only if the site stays away.
  const unsent = pressed?.goesOut && !isInAccess ? undefined : pressed;
  useLayoutEffect(() => {
    if (!unsent) return;
    const isNew = shown.current.unsent !== unsent;
    if (!isNew && shown.current.at !== window.scrollY) return;
    if (isNew && sending === "choose")
      line.current?.focus({ preventScroll: true });
    if (sending !== "now") showAboveBox(isInAccess, line.current);
    const at = canPress(sending) ? undefined : window.scrollY;
    shown.current = { unsent, at };
  }, [unsent, sending, isInAccess, running, notice]);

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
