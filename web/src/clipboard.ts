import { useState } from "react";

/** Copy a text, and tell what became of the last one. */
export function useCopy() {
  const [outcome, setOutcome] = useState<"pending" | "copied" | "refused">();
  const [value, setValue] = useState("");

  async function copy(text: string) {
    setValue(text);
    // A screen reader reads what changes in a status, so it comes empty first.
    setOutcome("pending");
    try {
      await navigator.clipboard.writeText(text);
      setOutcome("copied");
    } catch {
      // A browser can refuse, for example inside another app. It can do so at
      // once, before the page has emptied the status.
      await new Promise((resolve) => setTimeout(resolve));
      setOutcome("refused");
    }
  }

  function forget() {
    setOutcome(undefined);
  }

  return { outcome, value, copy, forget };
}
