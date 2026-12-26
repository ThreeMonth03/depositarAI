import { useState } from "react";

import type { SearchState } from "./api/endpoints";
import { useMessages } from "./locale";
import { currentQuestion } from "./search/current-question";
import { linkToSearch } from "./search/link";

function selectAll(field: HTMLInputElement | null) {
  field?.focus();
  field?.select();
}

function Preview({
  state,
  copy,
  pending,
}: {
  state: SearchState;
  copy: (question: string) => Promise<void>;
  pending: boolean;
}) {
  const m = useMessages();
  const { text, tooLong, omitted } = currentQuestion(state);
  if (tooLong) return <p>{m.linkTooLong}</p>;
  if (!text) return <p>{m.linkEmpty}</p>;
  return (
    <div className="copy-preview">
      <p>{text}</p>
      {omitted.length > 0 && (
        <p>{m.linkOmissions(omitted.join(m.listSeparator))}</p>
      )}
      <button type="button" disabled={pending} onClick={() => void copy(text)}>
        {m.copyDraft}
      </button>
    </div>
  );
}

/** Both links put a question into somebody else's search box. */
export function CopyLink({
  question,
  current,
}: {
  question: string;
  current?: SearchState;
}) {
  const m = useMessages();
  const [preview, setPreview] = useState(false);
  const [outcome, setOutcome] = useState<"pending" | "copied" | "refused">();
  const [link, setLink] = useState("");
  const pending = outcome === "pending";

  async function copy(text: string) {
    const address = linkToSearch(text);
    setLink(address);
    setOutcome("pending");
    try {
      await navigator.clipboard.writeText(address);
      setOutcome("copied");
    } catch {
      // A browser can refuse, for example inside another app.
      setOutcome("refused");
    }
  }

  return (
    <div className="copy-link">
      <button
        type="button"
        disabled={pending}
        onClick={() => void copy(question)}
      >
        {m.copyLink}
      </button>
      {current && (
        <button
          type="button"
          disabled={pending}
          aria-expanded={preview}
          onClick={() => {
            setOutcome(undefined);
            setPreview(!preview);
          }}
        >
          {m.copyCurrent}
        </button>
      )}
      {current && preview && (
        <Preview state={current} copy={copy} pending={pending} />
      )}
      {/* A screen reader reads what changes in it, so it comes empty first. */}
      <span aria-live="polite">{outcome === "copied" && m.linkCopied}</span>
      {outcome === "refused" && (
        <label>
          {m.copyLinkByHand}
          <input ref={selectAll} readOnly value={link} />
        </label>
      )}
    </div>
  );
}
