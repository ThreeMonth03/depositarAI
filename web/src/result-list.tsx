import type { ReactNode } from "react";
import { useId, useMemo, useRef, useState } from "react";

import type {
  Card,
  OverviewSentence,
  ReportInteraction,
  TurnResult,
} from "./api/endpoints";
import { CardDetails } from "./card-details";
import { CompareChoice, Comparison } from "./comparison";
import { FindableGroup } from "./findable-group";
import { Caret, FoldoutLabel } from "./foldout-label";
import { makeTopicHighlighter } from "./highlight-topic";
import { useMessages } from "./locale";
import { cardAnchor, ResultCard } from "./result-cards";
import type { AppliedConditions } from "./result-conditions";
import type { ResultSections } from "./search/result-sections";
import type { ResultView } from "./search/turn-views";

/** The rest of the list. It is folded only below a list that fits. */
function MoreResults({
  children,
  after,
  count,
  open,
  setOpen,
}: {
  children: ReactNode;
  after: ReactNode;
  count: number;
  open: boolean;
  setOpen: (open: boolean) => void;
}) {
  const m = useMessages();
  const region = useId();
  return (
    <div className="more-results">
      <button
        type="button"
        className="pill more-results-toggle"
        aria-expanded={open}
        aria-controls={region}
        onClick={() => {
          setOpen(!open);
        }}
      >
        {m.showMore}
        <Caret />
      </button>
      {!open && <p className="print-only">{m.resultsNotPrinted(count)}</p>}
      <FindableGroup
        id={region}
        open={open}
        onFound={() => {
          setOpen(true);
        }}
      >
        {children}
      </FindableGroup>
      {/* One button at a time: first what is folded, then what isn't loaded. */}
      {open && after}
    </div>
  );
}

function MoreResultSection({
  title,
  children,
}: {
  title: string;
  children: ReactNode;
}) {
  const heading = useId();
  if (!title) return <>{children}</>;
  return (
    <section className="more-results-section" aria-labelledby={heading}>
      <h3 id={heading}>{title}</h3>
      {children}
    </section>
  );
}

/** The datasets below the ones that surely fit, each group with its reason. */
function OtherResults({
  sections,
  render,
}: {
  sections: ResultSections;
  render: (indexes: number[], heading: "h4") => ReactNode;
}) {
  const m = useMessages();
  return [
    { title: m.conditionsNotConfirmed, indexes: sections.pending },
    { title: m.areaNotConfirmed, indexes: sections.noLocation },
    { title: sections.weakerTitle, indexes: sections.weaker },
  ].map(
    ({ title, indexes }) =>
      indexes.length > 0 && (
        <MoreResultSection key={title} title={title}>
          {render(indexes, "h4")}
        </MoreResultSection>
      ),
  );
}

export type Source = Pick<OverviewSentence, "field" | "resource_id"> & {
  id: string;
  citation: string;
};

/** Only the card that a citation has just opened leads back to it. */
function sourceForCard(id: string, source: Source | undefined) {
  if (source?.id !== id) return {};
  return { summaryHref: "#" + source.citation, source };
}

export function ResultList({
  source,
  cards,
  topic,
  words,
  sections,
  applied,
  report,
  anchor,
  summaryLink,
  canCompare,
  moreOpen,
  setMoreOpen,
  feedback,
  children,
}: {
  cards: Card[];
  topic: string | null;
  words: TurnResult["search_words"];
  sections: ResultSections;
  applied: AppliedConditions;
  report?: ReportInteraction;
  anchor: string;
  summaryLink: ResultView["summaryLink"];
  source?: Source;
  canCompare?: boolean;
  moreOpen: boolean;
  setMoreOpen: (open: boolean) => void;
  feedback: ReactNode;
  children: ReactNode;
}) {
  const m = useMessages();
  const [selected, setSelected] = useState<number[]>([]);
  const dialog = useRef<HTMLDialogElement>(null);
  const { relevant } = sections;
  const translation = words?.translation;
  const matchTopic = useMemo(
    () => makeTopicHighlighter(topic, translation),
    [topic, translation],
  );
  const selectable = canCompare && cards.length > 1;

  const renderCard = (
    index: number,
    heading: "h3" | "h4",
    duplicates?: ReactNode,
  ) => {
    const card = cards[index];
    const rank = index + 1;
    const id = cardAnchor(anchor, rank);
    return (
      <ResultCard
        key={card.dataset_id}
        {...{
          card,
          matchTopic,
          report,
          rank,
          id,
          applied,
          duplicates,
          heading,
        }}
        {...sourceForCard(id, summaryLink ? source : undefined)}
      >
        <CardDetails
          {...{ card, rank, applied, report }}
          selection={
            selectable && (
              <CompareChoice
                card={card}
                selected={selected.includes(index)}
                count={selected.length}
                onChange={() => {
                  setSelected(
                    selected.includes(index)
                      ? selected.filter((member) => member !== index)
                      : [...selected, index],
                  );
                }}
                dialog={dialog}
              />
            )
          }
        />
      </ResultCard>
    );
  };
  const renderSection = (indexes: number[], heading: "h3" | "h4") =>
    indexes.map((index) => {
      const duplicates = sections.duplicates.get(index) ?? [];
      return renderCard(
        index,
        heading,
        duplicates.length > 0 && (
          <details>
            <FoldoutLabel>{m.duplicates(duplicates.length)}</FoldoutLabel>
            {duplicates.map((member) => renderCard(member, heading))}
          </details>
        ),
      );
    });
  const { folds, nothingClose, pending, noLocation, weaker } = sections;
  const others = (folds || nothingClose) && (
    <OtherResults sections={sections} render={renderSection} />
  );
  return (
    <>
      {renderSection(sections.primary, "h3")}
      {folds ? (
        <MoreResults
          count={pending.length + noLocation.length + weaker.length}
          open={moreOpen}
          setOpen={setMoreOpen}
          after={children}
        >
          {others}
        </MoreResults>
      ) : (
        <>
          {others}
          {children}
        </>
      )}
      {feedback}
      {selectable && (
        <Comparison
          cards={cards}
          selected={selected}
          relevant={relevant}
          report={report}
          dialog={dialog}
        />
      )}
    </>
  );
}
