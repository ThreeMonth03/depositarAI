import { useState } from "react";

import type { TurnResult } from "./api/endpoints";
import { bringsHelp } from "./crisis-lines";
import { useMessages } from "./locale";
import type { SearchMessage } from "./search/messages";
import { questionFromFilters } from "./search/question-from-filters";
import { linkToSearch } from "./search/question-link";

export function topicLink(source: SearchMessage, reply?: SearchMessage) {
  if (
    source.role !== "user" ||
    source.localizedText ||
    bringsHelp(source, reply)
  )
    return null;
  return <CopyButton question={source.text} />;
}

function selectAll(field: HTMLInputElement | HTMLTextAreaElement | null) {
  field?.focus();
  field?.select();
}

function Preview({
  result,
  copy,
  pending,
}: {
  result: TurnResult;
  copy: (question: string) => Promise<void>;
  pending: boolean;
}) {
  const m = useMessages();
  const { text, tooLong, omitted, notApplied } = questionFromFilters(
    result.state,
    result.search,
  );
  if (tooLong) return <p>{m.linkTooLong}</p>;
  if (!text) return <p>{m.linkEmpty}</p>;
  return (
    <div className="copy-preview">
      <p>{text}</p>
      {notApplied.length > 0 && (
        <p>
          {m.sentenceEnd(m.filtersOmitted(notApplied.join(m.listSeparator)))}
        </p>
      )}
      {omitted.length > 0 && (
        <p>{m.linkOmissions(omitted.join(m.listSeparator))}</p>
      )}
      <button
        type="button"
        disabled={pending}
        onClick={() => void copy(linkToSearch(text))}
      >
        {m.copyDraft}
      </button>
    </div>
  );
}

function CopyFallback({
  value,
  multiline,
}: {
  value: string;
  multiline: boolean;
}) {
  const m = useMessages();
  return (
    <label>
      {multiline ? m.copySummaryByHand : m.copyLinkByHand}
      {multiline ? (
        <textarea ref={selectAll} readOnly value={value} rows={5} />
      ) : (
        <input ref={selectAll} readOnly value={value} />
      )}
    </label>
  );
}

export function CopyButton({
  question,
  current,
  summary,
}: {
  question?: string;
  current?: TurnResult;
  summary?: string;
}) {
  const m = useMessages();
  const [preview, setPreview] = useState(false);
  const [outcome, setOutcome] = useState<"pending" | "copied" | "refused">();
  const [value, setValue] = useState("");
  const pending = outcome === "pending";

  async function copy(text: string) {
    setValue(text);
    setOutcome("pending");
    try {
      await navigator.clipboard.writeText(text);
      setOutcome("copied");
    } catch {
      // A browser can refuse, for example inside another app.
      setOutcome("refused");
    }
  }

  return (
    <div className="copy-link">
      {(question || summary) && (
        <button
          type="button"
          disabled={pending}
          onClick={() => void copy(summary ?? linkToSearch(question ?? ""))}
        >
          {summary ? m.copySummary : m.copyLink}
        </button>
      )}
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
        <Preview result={current} copy={copy} pending={pending} />
      )}
      {/* A screen reader reads what changes in it, so it comes empty first. */}
      <span aria-live="polite">
        {outcome === "copied" && (summary ? m.codeCopied : m.linkCopied)}
      </span>
      {outcome === "refused" && (
        <CopyFallback value={value} multiline={Boolean(summary)} />
      )}
    </div>
  );
}
