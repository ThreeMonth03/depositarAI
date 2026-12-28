import type { Card } from "./api/endpoints";
import { datasetName } from "./card-facts";
import { coverageAxis } from "./coverage-axis";
import { useMessages } from "./locale";
import { cardAnchor, textLanguage } from "./result-cards";
import { coverageLabel } from "./result-conditions";

const percent = (value: number) => String(value) + "%";

export function CoverageTimeline({
  cards,
  anchor,
  reveal,
}: {
  cards: Card[];
  anchor: string;
  reveal: (id: string) => void;
}) {
  const m = useMessages();
  if (cards.length < 2) return null;
  const axis = coverageAxis(cards.map((card) => card.temporal_coverage));

  const row = (index: number, mark?: (typeof axis.marks)[number]) => {
    const card = cards[index];
    const rank = index + 1;
    const title = datasetName(card.title, m);
    const period = card.temporal_coverage;
    return (
      <button
        key={rank}
        type="button"
        onClick={() => {
          reveal(cardAnchor(anchor, rank));
        }}
      >
        <span lang={textLanguage(card, title)}>
          {rank}. {title}
        </span>
        <span>{coverageLabel(period) ?? m.timeGaps[period.status]}</span>
        {mark && (
          <span className="coverage-track" aria-hidden="true">
            <span
              className={mark.tick ? "tick" : undefined}
              style={{
                marginLeft: percent(mark.left),
                width: percent(mark.width),
              }}
            />
          </span>
        )}
      </button>
    );
  };

  return (
    <details className="coverage-timeline">
      <summary>{m.timeline.summary(cards.length)}</summary>
      {"first" in axis && (
        <div className="coverage-years">
          {axis.first}
          {axis.last !== axis.first && <span>{axis.last}</span>}
        </div>
      )}
      {axis.marks.map((mark) => row(mark.index, mark))}
      {axis.missing.length > 0 && m.timeline.missing(axis.missing.length)}
      {axis.missing.map((index) => row(index))}
    </details>
  );
}
