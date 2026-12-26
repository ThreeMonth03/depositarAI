import type { ReactNode } from "react";
import { Component, useEffect, useId, useRef, useState } from "react";
import { flushSync } from "react-dom";

import type {
  Card,
  ConditionEditor as EditorOptions,
  OverviewSentence,
  ReportInteraction,
  SearchState,
  TurnResult,
} from "./api/endpoints";
import { CompareChoice, Comparison } from "./comparison";
import type { ConditionChip, SubmitEdit } from "./condition-editor";
import { ConditionToolbar } from "./condition-editor";
import { makeTopicHighlighter } from "./highlight-topic";
import { useMessages } from "./locale";
import { isAreaPreference } from "./map-area";
import { RelaxConditions } from "./relax-conditions";
import { cardAnchor, ResultCard } from "./result-cards";
import type { AppliedConditions } from "./result-conditions";
import { gaps, resultChips } from "./result-conditions";
import { ConditionChanges, ResultNotices } from "./result-notices";
import { OverviewPanel, WhereToLook } from "./result-overview";
import type { ResultExportSnapshot } from "./search/export";
import {
  downloadFile,
  ResultExportError,
  serializeResultExport,
} from "./search/export";
import type { OverviewView } from "./search/messages";
import { missingDatasetLink } from "./search/missing-dataset-link";
import { isValueSearch } from "./search/notices";
import { mapCounts, type ResultSections } from "./search/result-sections";
import type { ResultView } from "./search/turn-views";
import { AnswerFeedback } from "./search-feedback";
import { restoreCard, visibleCard } from "./search-position";

function MoreResults({
  count,
  children,
  open,
  setOpen,
}: {
  count: number;
  children: ReactNode;
  open: boolean;
  setOpen: (open: boolean) => void;
}) {
  const m = useMessages();
  const region = useId();
  return (
    <div className="more-results">
      <button
        type="button"
        className="more-results-toggle"
        aria-expanded={open}
        aria-controls={region}
        onClick={() => {
          setOpen(!open);
        }}
      >
        {m.showPossibleMatches(count)}{" "}
        <span aria-hidden="true">{open ? "▴" : "▾"}</span>
      </button>
      <div id={region} hidden={!open}>
        {children}
      </div>
    </div>
  );
}

function MoreResultSection({
  title,
  reason,
  children,
}: {
  title: string;
  reason: string;
  children: ReactNode;
}) {
  const heading = useId();
  return (
    <section className="more-results-section" aria-labelledby={heading}>
      <h3 id={heading}>{title}</h3>
      <p>{reason}</p>
      {children}
    </section>
  );
}

function ExportControls({
  snapshot,
  canExport,
  expiring,
}: {
  snapshot: ResultExportSnapshot | null;
  expiring?: boolean;
  canExport?: (snapshot: ResultExportSnapshot) => boolean;
}) {
  const m = useMessages();
  const menuId = useId();
  const disclosure = useRef<HTMLDetailsElement>(null);
  const trigger = useRef<HTMLElement>(null);
  const [error, setError] = useState<
    "exportUnavailable" | "exportTooLarge" | "exportFailed" | ""
  >("");
  const available = snapshot !== null && canExport?.(snapshot) === true;

  function closeMenu() {
    trigger.current?.focus();
    if (disclosure.current) disclosure.current.open = false;
  }

  function download(format: "csv" | "json") {
    if (!snapshot || !canExport?.(snapshot)) {
      setError("exportUnavailable");
      return;
    }
    try {
      const file = serializeResultExport(snapshot, format);
      if (!canExport(snapshot)) {
        setError("exportUnavailable");
        return;
      }
      downloadFile(file);
      closeMenu();
    } catch (failure) {
      setError(
        failure instanceof ResultExportError && failure.message === "too_large"
          ? "exportTooLarge"
          : "exportFailed",
      );
    }
  }

  return (
    <>
      <details
        className="result-export"
        ref={disclosure}
        onToggle={(event) => {
          setError(
            event.currentTarget.open && !available ? "exportUnavailable" : "",
          );
        }}
        onBlur={(event) => {
          if (!event.currentTarget.contains(event.relatedTarget))
            event.currentTarget.open = false;
        }}
        onKeyDown={(event) => {
          if (event.key === "Escape" && event.currentTarget.open) {
            event.preventDefault();
            closeMenu();
          }
        }}
      >
        <summary ref={trigger} id={menuId}>
          {m.download}{" "}
          <span className="disclosure-caret" aria-hidden="true">
            ▾
          </span>
        </summary>
        <div className="export-actions">
          {(["csv", "json"] as const).map((format) => (
            <button
              key={format}
              type="button"
              aria-label={m.downloadFormat(format.toUpperCase())}
              disabled={!available}
              onClick={() => {
                download(format);
              }}
            >
              {format.toUpperCase()}
            </button>
          ))}
          {error && <p role="alert">{m[error]}</p>}
        </div>
      </details>
      {expiring && (
        <div className="result-expiry" role="status">
          {m.resultsExpiring}
          {available && (
            <>
              {" "}
              <a
                href={"#" + menuId}
                onClick={(event) => {
                  event.preventDefault();
                  if (disclosure.current) disclosure.current.open = true;
                  trigger.current?.focus();
                }}
              >
                {m.download}
              </a>
            </>
          )}
        </div>
      )}
    </>
  );
}

type ConditionEditor = {
  removedBox?: string;
  state: SearchState;
  tools: EditorOptions;
  disabled: boolean;
  notice?: ReactNode;
  onEdit: SubmitEdit;
  canChoosePlace: boolean;
};

function ListEnd({
  hasCards,
  showMore,
  retryCheck,
  isSettled,
  keywordOnly,
  conditionEditor,
}: {
  hasCards: boolean;
  showMore: boolean;
  retryCheck: boolean;
  isSettled: boolean;
  keywordOnly: boolean;
  conditionEditor?: ConditionEditor;
}) {
  const m = useMessages();
  if ((showMore || retryCheck) && conditionEditor)
    return (
      <button
        type="button"
        className="show-more-results"
        disabled={conditionEditor.disabled}
        onClick={() =>
          void conditionEditor.onEdit({ op: "repeat" }, (messages) =>
            retryCheck ? messages.retrySearch : messages.loadMoreResults,
          )
        }
      >
        {retryCheck ? m.retrySearch : m.loadMoreResults}
      </button>
    );
  if (!isSettled || keywordOnly || !hasCards) return null;
  return <p className="end-of-list">{m.endOfList}</p>;
}

const MAX_COMPARED_DATASETS = 3;

type Source = { id: string; field: OverviewSentence["field"] };

function ResultList({
  source,
  cards,
  topic,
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
  sections: ResultSections;
  applied: AppliedConditions;
  report?: ReportInteraction;
  anchor?: string;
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
  const matchTopic = makeTopicHighlighter(topic);
  const selectable = canCompare && cards.length > 1;

  function toggle(index: number) {
    setSelected((current) => {
      if (current.includes(index))
        return current.filter((member) => member !== index);
      return current.length < MAX_COMPARED_DATASETS
        ? [...current, index]
        : current;
    });
  }

  const renderCard = (
    index: number,
    heading: "h3" | "h4",
    duplicates?: ReactNode,
  ) => (
    <ResultCard
      key={cards[index].dataset_id}
      card={cards[index]}
      matchTopic={matchTopic}
      report={report}
      rank={index + 1}
      summaryHref={
        summaryLink?.ranks.has(index + 1) ? summaryLink.href : undefined
      }
      id={anchor && cardAnchor(anchor, index + 1)}
      field={
        anchor && source?.id === cardAnchor(anchor, index + 1)
          ? source.field
          : undefined
      }
      applied={applied}
      weak={relevant !== null && index >= relevant}
      duplicates={duplicates}
      heading={heading}
      selection={
        selectable && (
          <CompareChoice
            card={cards[index]}
            selected={selected.includes(index)}
            canSelect={selected.length < MAX_COMPARED_DATASETS}
            count={selected.length}
            onChange={() => {
              toggle(index);
            }}
            dialog={dialog}
          />
        )
      }
    />
  );
  const renderSection = (indexes: number[], heading: "h3" | "h4") =>
    indexes.map((index) => {
      const duplicates = sections.duplicates.get(index) ?? [];
      return renderCard(
        index,
        heading,
        duplicates.length > 0 && (
          <details>
            <summary>{m.duplicates(duplicates.length)}</summary>
            {duplicates.map((member) => renderCard(member, heading))}
          </details>
        ),
      );
    });
  const { primary, weaker, pending, noLocation, moreCount } = sections;
  return (
    <>
      {renderSection(primary, "h3")}
      {moreCount > 0 && (
        <MoreResults count={moreCount} open={moreOpen} setOpen={setMoreOpen}>
          {pending.length > 0 && (
            <MoreResultSection
              title={m.conditionsNotConfirmed}
              reason={m.sentenceEnd(gaps(pending.map((index) => cards[index])))}
            >
              {renderSection(pending, "h4")}
            </MoreResultSection>
          )}
          {noLocation.length > 0 && (
            <MoreResultSection
              title={m.areaNotConfirmed}
              reason={m.sentenceEnd(gaps(noLocation.map((i) => cards[i])))}
            >
              {renderSection(noLocation, "h4")}
            </MoreResultSection>
          )}
          {weaker.length > 0 && (
            <MoreResultSection
              title={m.possibleMatches}
              reason={m.weakerReason}
            >
              {renderSection(weaker, "h4")}
            </MoreResultSection>
          )}
        </MoreResults>
      )}
      {children}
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

type SummarySpace = { overview?: OverviewView; children: ReactNode };

// Read the card before React removes the reserved space. A layout effect
// would already see the shorter panel, even without browser scroll anchoring.
class KeepCardInPlace extends Component<SummarySpace> {
  getSnapshotBeforeUpdate(previous: SummarySpace) {
    const { overview } = this.props;
    if (!previous.overview || previous.overview === overview) return null;
    if (!overview || (overview.state === "failed" && !overview.retry))
      return visibleCard() ?? null;
    return null;
  }

  componentDidUpdate(
    _previous: SummarySpace,
    _state: unknown,
    position: ReturnType<typeof visibleCard> | null,
  ) {
    if (position) restoreCard(position);
  }

  render() {
    return this.props.children;
  }
}

function ResultHeader({
  cards,
  anchor,
  overview,
  onRetryOverview,
  onRevealCard,
  view,
  primary,
  countLabel,
  duration,
  topic,
  exportSnapshot,
  canExportSnapshot,
  expiring,
}: {
  cards: Card[];
  anchor?: string;
  overview?: OverviewView;
  onRetryOverview?: () => void;
  onRevealCard: (id: string, field: Source["field"]) => void;
  view: ResultView;
  primary: number;
  countLabel: string;
  duration?: number;
  topic: string | null;
  exportSnapshot?: ResultExportSnapshot | null;
  expiring?: boolean;
  canExportSnapshot?: (snapshot: ResultExportSnapshot) => boolean;
}) {
  const m = useMessages();
  return (
    <>
      {isValueSearch(view.result) && (
        <WhereToLook cards={cards} sections={view.sections} />
      )}
      {overview && anchor && (
        <OverviewPanel
          overview={overview}
          cards={cards}
          anchor={anchor}
          onRevealCard={onRevealCard}
          onRetry={view.canRetry ? onRetryOverview : undefined}
          announce={view.announce}
          showNote={view.showNote}
        />
      )}
      <div className="result-note">
        <div className="result-overview">
          <span className="result-total">
            <span className="result-count">{primary}</span> {countLabel}
            {duration !== undefined && (
              <span className="result-duration">
                {m.resultDuration(duration / 1000)}
              </span>
            )}
          </span>
          {topic && (
            <span className="search-topic">
              {m.topicLabel}
              {topic}
            </span>
          )}
        </div>
        {exportSnapshot !== undefined && (
          <ExportControls
            snapshot={exportSnapshot}
            canExport={canExportSnapshot}
            expiring={expiring}
          />
        )}
      </div>
    </>
  );
}

function FilterSummary({
  appliedCount,
  chips,
  topic,
}: {
  appliedCount: number;
  chips: ConditionChip[];
  topic: string | null;
}) {
  const m = useMessages();
  if (chips.length === 0) return null;
  return (
    <div
      className="conditions"
      role="group"
      aria-label={
        chips.length === appliedCount ? m.appliedFilters : m.adjustFilters
      }
    >
      {topic && (
        <span className="condition-chip search-topic">
          <span className="sr-only">{m.topicLabel}</span>
          {topic}
        </span>
      )}
      {chips.map(({ group, label, descriptions }) => (
        <span
          className="condition-chip"
          key={group}
          title={descriptions.join(m.detailSeparator)}
        >
          <span aria-hidden="true">{label()}</span>
          {descriptions.map((description) => (
            <span className="applied-item sr-only" key={description}>
              {description}
            </span>
          ))}
        </span>
      ))}
    </div>
  );
}

type Search = NonNullable<TurnResult["search"]>;

function suggestedChoices(
  chips: ConditionChip[],
  search: Search,
  editor?: ConditionEditor,
) {
  const preference = isAreaPreference(editor?.state.place);
  const available = chips.flatMap(({ group, label, id }) =>
    id && (group !== "place" || !preference) ? [{ group, label, id }] : [],
  );
  const offers = search.filter_suggestions;
  const topicOnlyCount = offers?.find(({ group }) => group === "all")?.count;
  if (!offers) return { choices: search.cards.length ? available : [] };
  const choices = offers.flatMap(({ group, count, example }) => {
    const chip = available.find((item) => item.group === group);
    return chip ? [{ ...chip, count, example }] : [];
  });
  return { choices, topicOnlyCount };
}

function resultFilters(
  result: TurnResult,
  search: Search,
  sections: ResultSections,
  conditionEditor?: ConditionEditor,
) {
  const hasConfirmed = search.cards.some(
    (item) => item.condition_status === "match",
  );
  const zeroConfirmed = sections.conditioned && !hasConfirmed;
  const { chips, appliedCount } = resultChips(
    result,
    conditionEditor?.tools.ids,
    conditionEditor?.state,
  );
  return {
    chips,
    appliedCount,
    relaxChoices: suggestedChoices(chips, search, conditionEditor),
    showTopic: !conditionEditor && chips.length === 0,
    canRelax:
      !sections.checkFailed &&
      (Boolean(search.filter_suggestions?.length) ||
        zeroConfirmed ||
        sections.primary.length === 0),
    unconfirmed: zeroConfirmed && search.cards.length > 0,
  };
}

function ResultFilters({
  search,
  sections,
  filters,
  topic,
  conditionEditor,
  keywordOnly,
  onJump,
}: {
  search: Search;
  sections: ResultSections;
  filters: ReturnType<typeof resultFilters>;
  topic: string | null;
  conditionEditor?: ConditionEditor;
  keywordOnly: boolean;
  onJump?: () => void;
}) {
  const m = useMessages();
  const counts = mapCounts(search, sections);
  const { chips, appliedCount } = filters;
  return (
    <>
      {!conditionEditor && (
        <FilterSummary
          appliedCount={appliedCount}
          chips={chips}
          topic={topic}
        />
      )}
      {conditionEditor && (
        <ConditionToolbar
          {...conditionEditor}
          onJump={onJump}
          chips={chips}
          facets={search.facets}
          topic={topic}
          appliedCount={appliedCount}
        />
      )}
      {conditionEditor?.notice}
      {keywordOnly && search.cards.length > 0 && (
        <p className="result-context">{m.keywordSearchNotice}</p>
      )}
      {counts && <p className="result-context">{counts}</p>}
    </>
  );
}

function ResultFeedback({ overview }: { overview?: OverviewView }) {
  if (overview && overview.state !== "failed") return null;
  return <AnswerFeedback />;
}

function MissingDataset(props: { search: Search; email?: string }) {
  const m = useMessages();
  const link = missingDatasetLink(props.search, props.email);
  return link ? (
    <p className="result-context">
      <a href={link}>{m.missingDataset}</a>
    </p>
  ) : null;
}

export function Results({
  operatorEmail,
  report,
  exportSnapshot,
  canExportSnapshot,
  expiring,
  anchor,
  overview,
  onRetryOverview,
  view,
  canRestore,
  conditionEditor,
  onRelax,
  disabled,
}: {
  operatorEmail?: string;
  report?: ReportInteraction;
  exportSnapshot?: ResultExportSnapshot | null;
  expiring?: boolean;
  canExportSnapshot?: (snapshot: ResultExportSnapshot) => boolean;
  anchor?: string;
  overview?: OverviewView;
  onRetryOverview?: () => void;
  view: ResultView;
  canRestore?: boolean;
  onRelax?: () => void;
  disabled?: boolean;
  conditionEditor?: ConditionEditor;
}) {
  const { result, sections } = view;
  const [moreOpen, setMoreOpen] = useState(false);
  const panel = useRef<HTMLDivElement>(null);
  const { cards } = result.search;
  const { label: countLabel, primary } = sections;

  const [source, setSource] = useState<Source>();
  useEffect(() => {
    function clearSource() {
      if (location.hash.slice(1) !== source?.id) setSource(undefined);
    }
    window.addEventListener("hashchange", clearSource);
    return () => {
      window.removeEventListener("hashchange", clearSource);
    };
  }, [source]);

  // Reveal the group before native fragment navigation so Back still works.
  function revealCard(id: string, field: Source["field"]) {
    const card = document.getElementById(id);
    if (!card || !panel.current?.contains(card)) return;
    const group = card.closest<HTMLDetailsElement>(".result-card details");
    if (group) group.open = true;
    flushSync(() => {
      if (!moreOpen && card.closest(".more-results")) setMoreOpen(true);
      setSource({ id, field });
      if (field === "description")
        card
          .querySelector<HTMLButtonElement>(
            ':scope > .description-toggle[aria-expanded="false"]',
          )
          ?.click();
    });
    for (const details of card.querySelectorAll<HTMLDetailsElement>(
      ".resource-context details:has([data-source-field])",
    ))
      details.open = true;
    card.focus({ preventScroll: true });
  }

  function jumpToFirstCard() {
    // Commit the closed editor before scrolling to the card. If every
    // result is folded, reveal the first section in the same update.
    flushSync(() => {
      if (primary.length === 0) setMoreOpen(true);
    });
    panel.current?.querySelector<HTMLElement>(".result-card")?.focus();
  }

  const { keywordOnly } = sections;
  const filters = resultFilters(
    result,
    result.search,
    sections,
    conditionEditor,
  );
  const topic = result.status === "ok" ? result.state.topic : null;
  const relax = filters.canRelax && (
    <RelaxConditions
      {...filters.relaxChoices}
      empty={!cards.length}
      showHint={!sections.emptyMessage}
      topic={topic}
      disabled={conditionEditor?.disabled ?? disabled}
      onEdit={conditionEditor?.onEdit}
      onRelax={onRelax}
    />
  );
  return (
    <div className="results" ref={panel}>
      <KeepCardInPlace overview={overview}>
        <ResultHeader
          cards={cards}
          anchor={anchor}
          overview={overview}
          onRetryOverview={onRetryOverview}
          onRevealCard={revealCard}
          view={view}
          primary={primary.length}
          countLabel={countLabel}
          duration={result.timing_ms.total}
          topic={filters.showTopic ? topic : null}
          exportSnapshot={exportSnapshot}
          canExportSnapshot={canExportSnapshot}
          expiring={expiring}
        />
      </KeepCardInPlace>
      <ResultNotices
        editor={conditionEditor}
        result={result}
        unconfirmed={filters.unconfirmed}
        canRestore={Boolean(canRestore)}
      />
      <ConditionChanges result={result} className="result-context" />
      <ResultFilters
        search={result.search}
        sections={sections}
        filters={filters}
        topic={topic}
        conditionEditor={conditionEditor}
        keywordOnly={keywordOnly}
        onJump={cards.length && anchor ? jumpToFirstCard : undefined}
      />
      {relax}
      <ResultList
        key={anchor}
        cards={cards}
        topic={topic}
        sections={sections}
        applied={result.search.applied_conditions}
        report={report}
        anchor={anchor}
        source={source}
        summaryLink={view.summaryLink}
        canCompare={view.current}
        moreOpen={moreOpen}
        setMoreOpen={setMoreOpen}
        feedback={<ResultFeedback overview={overview} />}
      >
        <ListEnd
          hasCards={cards.length > 0}
          showMore={view.showMore}
          retryCheck={sections.checkFailed && view.canChoosePlace}
          isSettled={view.isSettled}
          keywordOnly={keywordOnly}
          conditionEditor={conditionEditor}
        />
      </ResultList>
      <MissingDataset search={result.search} email={operatorEmail} />
    </div>
  );
}
