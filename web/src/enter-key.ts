import type { KeyboardEvent } from "react";

export function isEnter(event: KeyboardEvent) {
  return (
    event.key === "Enter" &&
    !event.defaultPrevented &&
    !event.repeat &&
    !event.nativeEvent.isComposing &&
    // Safari ends the composition before it sends the confirming key. Only
    // this old property still tells that key from an ordinary Enter.
    // eslint-disable-next-line @typescript-eslint/no-deprecated, sonarjs/deprecation
    event.keyCode !== 229
  );
}
