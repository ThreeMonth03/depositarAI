import { useRef, useState } from "react";

/** Copy a text, and tell what became of the last one. */
export function useCopy() {
  const [outcome, setOutcome] = useState<"pending" | "copied" | "refused">();
  const [value, setValue] = useState("");
  const latest = useRef(0);

  async function copy(text: string) {
    const attempt = ++latest.current;
    const settle = (result: "copied" | "refused") => {
      // The answer to an earlier copy says nothing about this one.
      if (attempt === latest.current) setOutcome(result);
    };
    setValue(text);
    // A screen reader reads what changes in a status, so it comes empty first.
    setOutcome("pending");
    try {
      await navigator.clipboard.writeText(text);
      settle("copied");
    } catch {
      // A browser can refuse, for example inside another app. It can do so at
      // once, before the page has emptied the status.
      await new Promise((resolve) => setTimeout(resolve));
      settle("refused");
    }
  }

  return { outcome, value, copy };
}
