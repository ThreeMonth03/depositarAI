import type { ToggleEvent } from "react";

import { useCopy } from "./clipboard";
import {
  columnPreview,
  firstNames,
  importGuide,
  rowMeaning,
} from "./csv-preview-text";
import type { CsvResourceContext } from "./generated/public-types";
import { useMessages } from "./locale";

function Example({ language, code }: { language: string; code: string }) {
  const m = useMessages();
  const { outcome, copy } = useCopy();
  return (
    <div className="csv-example">
      <button
        type="button"
        disabled={outcome === "pending"}
        onClick={() => void copy(code)}
      >
        {m.copyCode(language)}
      </button>
      <span aria-live="polite">
        {outcome === "copied" && m.codeCopied}
        {outcome === "refused" && m.copyCodeByHand}
      </span>
      <pre>{code}</pre>
    </div>
  );
}

function OpenFile({ file }: { file: CsvResourceContext }) {
  const m = useMessages();
  const guide = importGuide(file, m);
  if (!guide) return null;
  return (
    <details>
      <summary>{m.openCsv}</summary>
      <p>{guide.text}</p>
      {guide.examples && (
        <>
          <Example language="Python" code={guide.examples.python} />
          <Example language="R" code={guide.examples.r} />
        </>
      )}
    </details>
  );
}

function revealMatch({ currentTarget }: ToggleEvent<HTMLDetailsElement>) {
  if (!currentTarget.open) return;
  const panel = currentTarget.querySelector<HTMLElement>(".resource-columns");
  const first = panel?.querySelector("mark");
  if (!panel || !first) return;

  // Move only the preview. The summary keeps keyboard and screen reader focus.
  const box = panel.getBoundingClientRect();
  const match = first.getBoundingClientRect();
  if (match.top < box.top || match.bottom > box.bottom)
    panel.scrollTop += match.top - box.top;
}

export function CsvPreview({
  file,
  descriptions,
  source,
}: {
  source?: { "data-source-field": string; "aria-description": string };
  file: CsvResourceContext;
  descriptions?: { name: string; text: string }[];
}) {
  const m = useMessages();
  const { count, names, matches } = columnPreview(file, m);
  const meaning = rowMeaning(file, descriptions, m);
  const headings = file.matching_columns?.map((index) => file.columns[index]);
  return (
    <>
      <details onToggle={revealMatch}>
        <summary>
          {headings ? (
            <span className="matching-columns">
              {headings.join(m.listSeparator)}
            </span>
          ) : (
            <span>{firstNames(file, m)}</span>
          )}{" "}
          <span>{count}</span>
        </summary>
        <div
          className="resource-columns"
          role="group"
          // Keyboard users must be able to scroll back to earlier columns.
          // eslint-disable-next-line jsx-a11y-x/no-noninteractive-tabindex
          tabIndex={0}
          aria-label={m.csvExcerptLabel}
          {...source}
        >
          {names.map((column, index) =>
            matches.includes(index) ? (
              <mark key={index}>
                <span className="sr-only">{m.matchingColumn}</span>
                <code>{column}</code>
              </mark>
            ) : (
              <code key={index}>{column}</code>
            ),
          )}
        </div>
      </details>
      {meaning && <p>{meaning}</p>}
      <OpenFile file={file} />
    </>
  );
}
