import type { RefObject } from "react";
import { useId } from "react";

import type { Card, ReportInteraction } from "./api/endpoints";
import { comparisonRows } from "./comparison-rows";
import { useMessages } from "./locale";
import { DatasetLink, reportDatasetOpen } from "./result-cards";
import { unknownFields, unknownLabel } from "./result-conditions";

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
  return (
    <div className="compare-choice">
      <label>
        <input
          type="checkbox"
          aria-label={text.choose(card.title.trim() || m.untitledDataset)}
          checked={selected}
          disabled={!selected && count === 3}
          onChange={onChange}
        />
        {text.select}
      </label>
      {selected && count === 1 && <span>{text.more}</span>}
      {selected && count > 1 && (
        <button
          type="button"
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
    </div>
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
  const count = selected.length;
  const chosen = selected.map((index) => cards[index]);
  return (
    <>
      <span role="status" className="comparison-status sr-only">
        {text.count(count)}
        {count === 1 && ` · ${text.more}`}
      </span>
      {count >= 2 && (
        <dialog ref={dialog} className="comparison" aria-labelledby={heading}>
          <div className="comparison-heading">
            <h2 id={heading}>{text.title}</h2>
            <button
              type="button"
              onClick={() => {
                dialog.current?.close();
              }}
            >
              {text.back}
            </button>
          </div>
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
                  {selected.map((index) => (
                    <ColumnTitle
                      key={index}
                      card={cards[index]}
                      rank={index + 1}
                      weak={relevant !== null && index >= relevant}
                      report={report}
                    />
                  ))}
                </tr>
              </thead>
              <tbody>
                {comparisonRows(chosen, m).map(({ label, values, same }) => (
                  <tr key={label} className={same ? "same" : undefined}>
                    <th scope="row">{label}</th>
                    {values.map((value, index) => (
                      <td key={selected[index]}>{value}</td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </dialog>
      )}
    </>
  );
}
