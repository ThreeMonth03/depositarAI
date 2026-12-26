import { useState } from "react";

import { columnPreview, importExamples } from "./csv";
import type { CsvResourceContext } from "./generated/public-types";
import { useMessages } from "./locale";

function Example({ language, code }: { language: string; code: string }) {
  const m = useMessages();
  const [message, setMessage] = useState("");
  async function copy() {
    try {
      await navigator.clipboard.writeText(code);
      setMessage(m.codeCopied);
    } catch {
      setMessage(m.copyCodeByHand);
    }
  }
  return (
    <div className="csv-example">
      <button type="button" onClick={() => void copy()}>
        {m.copyCode(language)}
      </button>
      <span aria-live="polite">{message}</span>
      <pre>{code}</pre>
    </div>
  );
}

function OpenFile({ file }: { file: CsvResourceContext }) {
  const m = useMessages();
  const layout = file.csv_layout;
  if (!layout) return null;
  const examples = importExamples(layout);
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
}: {
  file: CsvResourceContext;
  descriptions?: { name: string; text: string }[];
}) {
  const m = useMessages();
  const { count, names } = columnPreview(file, m);
  const sentence = file.one_row;
  const shown =
    sentence &&
    descriptions?.some(
      ({ name, text }) => name === file.name && text.includes(sentence),
    );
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
            <span>{m.csvExcerpt}</span>
          )}{" "}
          <span>{count}</span>
        </summary>
        <div
          className="resource-columns"
          // Keyboard users must be able to scroll the columns sideways.
          // eslint-disable-next-line jsx-a11y-x/no-noninteractive-tabindex
          tabIndex={0}
          aria-label={m.csvExcerptLabel}
        >
          {names.map((column, index) => (
            <code key={index}>{column}</code>
          ))}
        </div>
      </details>
      {!shown && <p>{sentence ? m.oneRow(sentence) : m.unknownRow}</p>}
      <OpenFile file={file} />
    </>
  );
}
