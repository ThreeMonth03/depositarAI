import { useState } from "react";

import {
  columnPreview,
  firstNames,
  importExamples,
  rowMeaning,
} from "./csv-preview-text";
import type { CsvResourceContext } from "./generated/public-types";
import { useMessages } from "./locale";

function Example({ language, code }: { language: string; code: string }) {
  const m = useMessages();
  const [outcome, setOutcome] = useState<"codeCopied" | "copyCodeByHand">();
  async function copy() {
    try {
      await navigator.clipboard.writeText(code);
      setOutcome("codeCopied");
    } catch {
      setOutcome("copyCodeByHand");
    }
  }
  return (
    <div className="csv-example">
      <button type="button" onClick={() => void copy()}>
        {m.copyCode(language)}
      </button>
      <span aria-live="polite">{outcome && m[outcome]}</span>
      <pre>{code}</pre>
    </div>
  );
}

function OpenFile({ file }: { file: CsvResourceContext }) {
  const m = useMessages();
  const layout = file.csv_layout;
  if (!layout) return null;
  const examples = importExamples(layout, m);
  if (!examples || !layout.separator) return null;
  return (
    <details>
      <summary>{m.openCsv}</summary>
      <p>
        {m.csvSettings(
          layout.encoding,
          m.csvSeparators[layout.separator],
          layout.header_line,
        )}
      </p>
      <p>{m.csvInstructions}</p>
      <Example language="Python" code={examples.python} />
      <Example language="R" code={examples.r} />
    </details>
  );
}

export function CsvPreview({
  file,
  descriptions,
  source,
}: {
  source?: { "data-source-field": string; role: string; "aria-label": string };
  file: CsvResourceContext;
  descriptions?: { name: string; text: string }[];
}) {
  const m = useMessages();
  const { count, names } = columnPreview(file, m);
  const meaning = rowMeaning(file, descriptions, m);
  const matches = file.matching_columns?.map((index) => file.columns[index]);
  return (
    <>
      <details>
        <summary>
          {matches ? (
            <span className="matching-columns">
              {matches.join(m.listSeparator)}
            </span>
          ) : (
            <span>{firstNames(file, m)}</span>
          )}{" "}
          <span>{count}</span>
        </summary>
        <div
          className="resource-columns"
          // Keyboard users must be able to scroll the columns sideways.
          // eslint-disable-next-line jsx-a11y-x/no-noninteractive-tabindex
          tabIndex={0}
          aria-label={m.csvExcerptLabel}
          {...source}
        >
          {names.map((column, index) => (
            <code key={index}>{column}</code>
          ))}
        </div>
      </details>
      {meaning && <p>{meaning}</p>}
      <OpenFile file={file} />
    </>
  );
}
