import type { RefObject } from "react";
import { useId, useState } from "react";

import type { Card, ReportInteraction } from "./api/endpoints";
import { datasetName } from "./card-facts";
import {
  comparisonDescription,
  comparisonNotes,
  comparisonRows,
} from "./comparison-rows";
import { useMessages } from "./locale";
import { DatasetLink, reportDatasetOpen } from "./result-cards";
import { unknownFields, unknownLabel } from "./result-conditions";
import { downloadFile, serializeCitations } from "./search/export";
import { isWeakMatch } from "./search/result-sections";
import { keepInPlace } from "./search-position";

const MAX_COMPARED_DATASETS = 3;

export function CompareChoice({
  card,
  selected,
  count,
  onChange,
  dialog,
}: {
  card: Card;
  selected: boolean;
  count: number;
  onChange: () => void;
  dialog: RefObject<HTMLDialogElement | null>;
}) {
  const m = useMessages();
  const text = m.comparison;
  const action = selected ? text.remove : text.add;
  const isFull = !selected && count >= MAX_COMPARED_DATASETS;
  return (
    <>
      <button
        type="button"
        className="text-action"
        aria-label={m.labelled(action, datasetName(card.title, m))}
        aria-disabled={isFull}
        onClick={({ currentTarget }) => {
          // The other chosen cards get or lose a button as well.
          if (!isFull) keepInPlace(currentTarget, onChange);
        }}
      >
        {action}
      </button>
      {isFull && <span>{text.full}</span>}
      {selected && count === 1 && <span>{text.more}</span>}
      {selected && count > 1 && (
        <button
          type="button"
          className="text-action"
          aria-haspopup="dialog"
          onClick={(event) => {
            // Some browsers don't focus a clicked button before opening.
            event.currentTarget.focus({ preventScroll: true });
            dialog.current?.showModal();
          }}
        >
          {text.view(count)}
        </button>
      )}
    </>
  );
}

function ColumnTitle({
  card,
  rank,
  weak,
  report,
}: {
  card: Card;
  rank: number;
  weak: boolean;
  report?: ReportInteraction;
}) {
  const m = useMessages();
  return (
    <th scope="col">
      <DatasetLink
        card={card}
        onOpen={() => {
          reportDatasetOpen(report, card, rank);
        }}
      />
      {weak && <span>{m.weakerLabel}</span>}
      {card.condition_status === "unknown" && (
        <span>{unknownLabel(unknownFields(card))}</span>
      )}
    </th>
  );
}

export function Comparison({
  cards,
  selected,
  relevant,
  report,
  dialog,
}: {
  cards: Card[];
  selected: number[];
  relevant: number | null;
  report?: ReportInteraction;
  dialog: RefObject<HTMLDialogElement | null>;
}) {
  const m = useMessages();
  const text = m.comparison;
  const heading = useId();
  const description = useId();
  const [failed, setFailed] = useState(false);
  const count = selected.length;
  const chosen = selected.map((index) => ({
    card: cards[index],
    weak: isWeakMatch(index, relevant),
  }));
  const rows =
    count >= 2
      ? comparisonRows(
          chosen.map(({ card }) => card),
          m,
        )
      : [];

  function save(format: "txt" | "ris") {
    try {
      const time = new Date().toISOString();
      downloadFile(
        format === "ris"
          ? serializeCitations(
              chosen.map((entry) => entry.card),
              format,
            )
          : {
              content: comparisonNotes(chosen, rows, m, time),
              mime: "text/plain;charset=utf-8",
              filename: `comparison-${time.replaceAll(/[:.]/g, "-")}.txt`,
            },
      );
      setFailed(false);
    } catch {
      setFailed(true);
    }
  }
  return (
    <>
      <span role="status" className="comparison-status sr-only">
        {text.count(count)}
        {count === 1 && ` · ${text.more}`}
      </span>
      {count >= 2 && (
        <dialog
          ref={dialog}
          className="comparison"
          onClose={() => {
            setFailed(false);
          }}
          aria-labelledby={heading}
          aria-describedby={description}
        >
          <div className="comparison-heading">
            <h2 id={heading}>{text.title}</h2>
            <button
              type="button"
              className="pill"
              onClick={() => {
                dialog.current?.close();
              }}
            >
              {text.back}
            </button>
          </div>
          <p id={description} className="sr-only">
            {comparisonDescription(rows, m)}
          </p>
          {count === 3 && <p>{text.scroll}</p>}
          <div
            className="comparison-scroll"
            role="region"
            aria-label={m.datasetInfo}
            // The table can scroll in both directions on a phone.
            // eslint-disable-next-line jsx-a11y-x/no-noninteractive-tabindex
            tabIndex={0}
          >
            <table aria-labelledby={heading}>
              <thead>
                <tr>
                  <th scope="col">{m.datasetInfo}</th>
                  {chosen.map(({ card, weak }, position) => (
                    <ColumnTitle
                      key={selected[position]}
                      card={card}
                      rank={selected[position] + 1}
                      weak={weak}
                      report={report}
                    />
                  ))}
                </tr>
              </thead>
              <tbody>
                {rows.map(({ label, values, same, spansColumns }) => (
                  <tr key={label} className={same ? "same" : undefined}>
                    <th scope="row">{label}</th>
                    {values.map((value, index) => (
                      <td
                        key={selected[index]}
                        colSpan={spansColumns ? count : undefined}
                      >
                        {value}
                      </td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <div className="comparison-heading comparison-downloads">
            <button
              type="button"
              className="text-action"
              onClick={() => {
                save("txt");
              }}
            >
              {text.save}
            </button>
            <button
              type="button"
              className="text-action"
              onClick={() => {
                save("ris");
              }}
            >
              {m.downloadCitations}
            </button>
            <span role="status">{failed && m.exportFailed}</span>
          </div>
        </dialog>
      )}
    </>
  );
}
