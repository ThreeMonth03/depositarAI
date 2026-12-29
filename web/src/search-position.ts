import { flushSync } from "react-dom";

type CardPosition = { id: string; top: number };

// The preceding card can still show a few pixels above the one in view.
export function visibleCard() {
  let position: CardPosition | undefined;
  let visible = 0;
  const cards = ".result-card[id]:not([hidden] *, details:not([open]) *)";
  for (const card of document.querySelectorAll(cards)) {
    const { top, bottom } = card.getBoundingClientRect();
    const height = Math.min(bottom, window.innerHeight) - Math.max(top, 0);
    if (height > visible) {
      position = { id: card.id, top };
      visible = height;
    }
  }
  return position;
}

export function restoreCard(position?: CardPosition) {
  if (!position) return false;
  const card = document.getElementById(position.id);
  if (!card?.getClientRects().length) return false;
  window.scrollBy(0, card.getBoundingClientRect().top - position.top);
  return true;
}

/** Change the page, and scroll so that the pressed control stays in place. */
export function keepInPlace(control: Element, change: () => void) {
  const { top } = control.getBoundingClientRect();
  flushSync(change);
  window.scrollBy(0, control.getBoundingClientRect().top - top);
}
