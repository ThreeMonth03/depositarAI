import type { MouseEvent } from "react";

/** Whether a click opens a link here, and not in a new tab or a window. */
export const isPlainClick = (event: MouseEvent) =>
  !event.button &&
  !event.metaKey &&
  !event.ctrlKey &&
  !event.shiftKey &&
  !event.altKey;

/** Take over a plain click, and leave the others to the browser. */
export function followHere(event: MouseEvent<HTMLAnchorElement>) {
  if (!isPlainClick(event)) return false;
  event.preventDefault();
  return true;
}
