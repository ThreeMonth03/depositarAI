import { useState } from "react";

import { useMessages } from "./locale";
import { linkToSearch } from "./search/link";

function selectAll(field: HTMLInputElement | null) {
  field?.focus();
  field?.select();
}

/** Copy a link that puts the question into the search box of somebody else. */
export function CopyLink({ question }: { question: string }) {
  const m = useMessages();
  const [outcome, setOutcome] = useState<"pending" | "copied" | "refused">();
  const link = linkToSearch(question);

  async function copy() {
    setOutcome("pending");
    try {
      await navigator.clipboard.writeText(link);
      setOutcome("copied");
    } catch {
      // A browser can refuse, for example inside another app.
      setOutcome("refused");
    }
  }

  return (
    <div className="copy-link">
      <button type="button" onClick={() => void copy()}>
        {m.copyLink}
      </button>
      {/* A screen reader reads what changes in it, so it comes empty first. */}
      {outcome && (
        <span aria-live="polite">{outcome === "copied" && m.linkCopied}</span>
      )}
      {outcome === "refused" && (
        <label>
          {m.copyLinkByHand}
          <input ref={selectAll} readOnly value={link} />
        </label>
      )}
    </div>
  );
}
