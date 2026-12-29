import { useCopy } from "./clipboard";
import { useMessages } from "./locale";

function selectAll(field: HTMLTextAreaElement | null) {
  field?.focus();
  field?.select();
}

/** A browser can refuse to copy. Then the visitor gets the text itself. */
export function CopyByHand({
  value,
  label,
  rows,
}: {
  value: string;
  label: string;
  rows: number;
}) {
  return (
    <label className="copy-by-hand">
      {label}
      <textarea ref={selectAll} readOnly value={value} rows={rows} />
    </label>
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
      <button
        type="button"
        className="text-action"
        onClick={() => void copy(text)}
      >
        {label}
      </button>
      <span aria-live="polite">{outcome === "copied" && m.codeCopied}</span>
      {outcome === "refused" && (
        <CopyByHand value={value} label={labelByHand} rows={5} />
      )}
    </div>
  );
}
