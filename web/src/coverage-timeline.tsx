import type { Card } from "./api/endpoints";
import { datasetName } from "./card-facts";
import { coverageAxis } from "./coverage-axis";
import { useMessages } from "./locale";
import { followHere } from "./plain-click";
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
  const axis = coverageAxis(cards.map((card) => card.temporal_coverage));

  const row = (index: number, mark?: (typeof axis.marks)[number]) => {
    const card = cards[index];
    const rank = index + 1;
    const title = datasetName(card.title, m);
    const target = cardAnchor(anchor, rank);
    const period = card.temporal_coverage;
    return (
      <div className="coverage-row" key={rank}>
        <a
          className="text-action"
          href={`#${target}`}
          lang={textLanguage(card, title)}
          onClick={(event) => {
            if (followHere(event)) reveal(target);
          }}
        >
          {rank}. {title}
        </a>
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
      </div>
    );
  };

  return (
    <div className="coverage-timeline">
      {"first" in axis && (
        <div className="coverage-years">
          {axis.first}
          {axis.last !== axis.first && <span>{axis.last}</span>}
        </div>
      )}
      {axis.marks.map((mark) => row(mark.index, mark))}
      {axis.missing.length > 0 && (
        <p>{m.periodsMissing(axis.missing.length)}</p>
      )}
      {axis.missing.map((index) => row(index))}
    </div>
  );
}
