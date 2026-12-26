import type { KeyboardEvent } from "react";

export function isEnter(event: KeyboardEvent) {
  // Some keyboards end composition before sending the confirming key.
  return (
    event.key === "Enter" &&
    !event.nativeEvent.isComposing &&
    event.keyCode !== 229
  );
}
