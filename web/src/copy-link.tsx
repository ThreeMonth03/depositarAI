import { useState } from "react";

import type { TurnResult } from "./api/endpoints";
import { useCopy } from "./clipboard";
import { bringsHelp } from "./crisis-lines";
import { useMessages } from "./locale";
import type { SearchMessage } from "./search/messages";
import { questionFromFilters } from "./search/question-from-filters";
import { linkToSearch } from "./search/question-link";

function selectAll(field: HTMLInputElement | HTMLTextAreaElement | null) {
  field?.focus();
  field?.select();
}

function CopyButton({
  label,
  pending,
  onCopy,
}: {
  label: string;
  pending: boolean;
  onCopy: () => Promise<void>;
}) {
  return (
    <button type="button" disabled={pending} onClick={() => void onCopy()}>
      {label}
    </button>
  );
}

/** Copy a text, or show it for a copy by hand. */
export function CopyText({
  text,
  label,
  labelByHand,
}: {
  text: string;
  label: string;
  labelByHand: string;
}) {
  const m = useMessages();
  const { outcome, value, copy } = useCopy();
  return (
    <div className="copy-link">
      <CopyButton
        label={label}
        pending={outcome === "pending"}
        onCopy={() => copy(text)}
      />
      <span aria-live="polite">{outcome === "copied" && m.codeCopied}</span>
      {outcome === "refused" && (
        <label>
          {labelByHand}
          <textarea ref={selectAll} readOnly value={value} rows={5} />
        </label>
      )}
    </div>
  );
}

function LinkOutcome({
  outcome,
  value,
}: Pick<ReturnType<typeof useCopy>, "outcome" | "value">) {
  const m = useMessages();
  return (
    <>
      <span aria-live="polite">{outcome === "copied" && m.linkCopied}</span>
      {outcome === "refused" && (
        <label>
          {m.copyLinkByHand}
          <input ref={selectAll} readOnly value={value} />
        </label>
      )}
    </>
  );
}

function CopyQuestionLink({ question }: { question: string }) {
  const m = useMessages();
  const { outcome, value, copy } = useCopy();
  return (
    <div className="copy-link">
      <CopyButton
        label={m.copyLink}
        pending={outcome === "pending"}
        onCopy={() => copy(linkToSearch(question))}
      />
      <LinkOutcome outcome={outcome} value={value} />
    </div>
  );
}

export function topicLink(source: SearchMessage, reply?: SearchMessage) {
  if (
    source.role !== "user" ||
    source.localizedText ||
    bringsHelp(source, reply)
  )
    return null;
  return <CopyQuestionLink question={source.text} />;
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
      <CopyButton
        label={m.copyDraft}
        pending={pending}
        onCopy={() => copy(linkToSearch(text))}
      />
    </div>
  );
}

/** Show a question with the filters in force before copying its link. */
export function CopyCurrentSearch({ result }: { result: TurnResult }) {
  const m = useMessages();
  const [preview, setPreview] = useState(false);
  const { outcome, value, copy, forget } = useCopy();
  const pending = outcome === "pending";
  return (
    <div className="copy-link">
      <button
        type="button"
        disabled={pending}
        aria-expanded={preview}
        onClick={() => {
          forget();
          setPreview(!preview);
        }}
      >
        {m.copyCurrent}
      </button>
      {preview && <Preview result={result} copy={copy} pending={pending} />}
      <LinkOutcome outcome={outcome} value={value} />
    </div>
  );
}
