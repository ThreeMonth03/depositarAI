import type { ComponentProps } from "react";
import { Fragment } from "react";

import { columnPreview, layoutNote, rowMeaning } from "./csv-preview-text";
import type { CsvResourceContext } from "./generated/public-types";
import { useMessages } from "./locale";
import { ShortText } from "./short-text";

export function CsvPreview({
  file,
  descriptions,
  source,
}: {
  source: ComponentProps<typeof ShortText>["source"];
  file: CsvResourceContext;
  descriptions?: { name: string; text: string }[];
}) {
  const m = useMessages();
  const { names, matches, headings } = columnPreview(file, m);
  const total = file.csv_layout?.column_count;
  const meaning = rowMeaning(file, descriptions);
  const layout = layoutNote(file, m);
  return (
    <>
      {meaning && <p>{meaning}</p>}
      <ShortText
        lines={2}
        button={m.showColumns(file.columns.length, total)}
        source={source}
      >
        {m.columnNames(total === file.columns.length ? undefined : total)}
        {names.map((column, index) => {
          const match = matches.indexOf(index);
          return (
            <Fragment key={index}>
              {index > 0 && m.listSeparator}
              {match < 0 ? (
                column
              ) : (
                <mark>
                  <span className="sr-only">{m.matchingColumn}</span>
                  {headings?.[match]}
                </mark>
              )}
            </Fragment>
          );
        })}
      </ShortText>
      {layout && <p>{layout}</p>}
    </>
  );
}
