import type { ToggleEvent } from "react";

import { useCopy } from "./clipboard";
import {
  columnPreview,
  firstNames,
  importGuide,
  rowMeaning,
} from "./csv-preview-text";
import { FoldoutLabel } from "./foldout-label";
import type { CsvResourceContext } from "./generated/public-types";
import { useMessages } from "./locale";

function Example({ language, code }: { language: string; code: string }) {
  const m = useMessages();
  const { outcome, copy } = useCopy();
  return (
    <div className="csv-example">
      <button
        type="button"
        className="text-action"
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
      <FoldoutLabel>{m.readCsv}</FoldoutLabel>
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
  const { names, matches, headings } = columnPreview(file, m);
  const meaning = rowMeaning(file, descriptions);
  return (
    <>
      <p className="column-names">
        {headings ? m.matchingColumns(headings) : firstNames(file, m)}
      </p>
      {meaning && <p>{meaning}</p>}
      <details onToggle={revealMatch}>
        <FoldoutLabel>
          {m.showColumns(file.columns.length, file.csv_layout?.column_count)}
        </FoldoutLabel>
        <div
          className="resource-columns"
          role="group"
          // Keyboard users must be able to scroll back to earlier columns.
          // eslint-disable-next-line jsx-a11y-x/no-noninteractive-tabindex
          tabIndex={0}
          aria-label={m.csvExcerptLabel}
          {...source}
        >
          {names.map((column, index) => {
            const match = matches.indexOf(index);
            return match >= 0 ? (
              <mark key={index}>
                <span className="sr-only">{m.matchingColumn}</span>
                <code>{headings?.[match]}</code>
              </mark>
            ) : (
              <code key={index}>{column}</code>
            );
          })}
        </div>
      </details>
      <OpenFile file={file} />
    </>
  );
}
