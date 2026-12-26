import type { ReactNode } from "react";
import { useId, useRef, useState } from "react";

import type {
  Card,
  ConditionEditor as EditorOptions,
  ReportInteraction,
  SearchState,
  TurnResult,
} from "./api/endpoints";
import { CompareChoice, Comparison } from "./comparison";
import type { ConditionChip, SubmitEdit } from "./condition-editor";
import { ConditionToolbar, RelaxConditions } from "./condition-editor";
import { useMessages } from "./locale";
import { isAreaPreference } from "./map-area";
import { cardAnchor, ResultCard } from "./result-cards";
import type { AppliedConditions } from "./result-conditions";
import {
  conditionChips,
  gaps,
  markInferredLanguages,
} from "./result-conditions";
import { ConditionChanges, ResultNotices } from "./result-notices";
import { OverviewPanel } from "./result-overview";
import type { ResultExportSnapshot } from "./search/export";
import { ResultExportError, serializeResultExport } from "./search/export";
import type { OverviewView } from "./search/messages";
import type { ResultSections } from "./search/summary";
import { AnswerFeedback } from "./search-feedback";
import { topicMatcher } from "./topic-match";

function MoreResults({
  count,
  children,
}: {
  count: number;
  children: ReactNode;
}) {
  const m = useMessages();
  const [open, setOpen] = useState(false);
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
}: {
  snapshot: ResultExportSnapshot | null;
  canExport?: (snapshot: ResultExportSnapshot) => boolean;
}) {
  const m = useMessages();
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
    let url: string | undefined;
    let link: HTMLAnchorElement | undefined;
    try {
      const file = serializeResultExport(snapshot, format);
      if (!canExport(snapshot)) {
        setError("exportUnavailable");
        return;
      }
      url = URL.createObjectURL(new Blob([file.content], { type: file.mime }));
      link = document.createElement("a");
      link.href = url;
      link.download = file.filename;
      document.body.append(link);
      link.click();
      closeMenu();
    } catch (failure) {
      setError(
        failure instanceof ResultExportError && failure.message === "too_large"
          ? "exportTooLarge"
          : "exportFailed",
      );
    } finally {
      link?.remove();
      if (url) {
        const used = url;
        window.setTimeout(() => {
          URL.revokeObjectURL(used);
        }, 0);
      }
    }
  }

  return (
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
      <summary ref={trigger}>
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
  );
}

type ConditionEditor = {
  state: SearchState;
  tools: EditorOptions;
  disabled: boolean;
  notice?: ReactNode;
  onEdit: SubmitEdit;
};

function ListEnd({
  hasCards,
  showMore,
  isSettled,
  keywordOnly,
  conditionEditor,
}: {
  hasCards: boolean;
  showMore: boolean;
  isSettled: boolean;
  keywordOnly: boolean;
  conditionEditor?: ConditionEditor;
}) {
  const m = useMessages();
  if (showMore && conditionEditor)
    return (
      <button
        type="button"
        className="show-more-results"
        disabled={conditionEditor.disabled}
        onClick={() =>
          void conditionEditor.onEdit(
            { op: "repeat" },
            (messages) => messages.loadMoreResults,
          )
        }
      >
        {m.loadMoreResults}
      </button>
    );
  if (!isSettled || keywordOnly || !hasCards) return null;
  return <p className="end-of-list">{m.endOfList}</p>;
}

function ResultList({
  cards,
  topic,
  sections,
  applied,
  report,
  anchor,
  canCompare,
  relax,
  feedback,
  children,
}: {
  cards: Card[];
  topic: string | null;
  sections: ResultSections;
  applied: AppliedConditions;
  report?: ReportInteraction;
  anchor?: string;
  canCompare?: boolean;
  relax: ReactNode;
  feedback: ReactNode;
  children: ReactNode;
}) {
  const m = useMessages();
  const [selected, setSelected] = useState<number[]>([]);
  const dialog = useRef<HTMLDialogElement>(null);
  const { relevant } = sections;
  const matchTopic = topicMatcher(topic);
  const selectable = canCompare && cards.length > 1;

  function toggle(index: number) {
    setSelected((current) => {
      if (current.includes(index))
        return current.filter((member) => member !== index);
      return current.length < 3 ? [...current, index] : current;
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
      id={anchor && cardAnchor(anchor, index + 1)}
      applied={applied}
      weak={relevant !== null && index >= relevant}
      duplicates={duplicates}
      heading={heading}
      selection={
        selectable && (
          <CompareChoice
            card={cards[index]}
            selected={selected.includes(index)}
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
  const { primary, weaker, pending, noLocation } = sections;
  const moreCount = pending.length + noLocation.length + weaker.length;
  const zeroStrong = primary.length === 0;
  return (
    <>
      {renderSection(primary, "h3")}
      {zeroStrong && relax}
      {moreCount > 0 && (
        <MoreResults count={moreCount}>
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
              reason={m.sentenceEnd(m.placeMissing)}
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

function ResultHeader({
  cards,
  anchor,
  overview,
  onRetryOverview,
  announceOverview,
  showOverviewNote,
  primary,
  countLabel,
  duration,
  topic,
  exportSnapshot,
  canExportSnapshot,
}: {
  cards: Card[];
  anchor?: string;
  overview?: OverviewView;
  onRetryOverview?: () => void;
  announceOverview?: boolean;
  showOverviewNote?: boolean;
  primary: number;
  countLabel: string;
  duration?: number;
  topic: string | null;
  exportSnapshot?: ResultExportSnapshot | null;
  canExportSnapshot?: (snapshot: ResultExportSnapshot) => boolean;
}) {
  const m = useMessages();
  return (
    <>
      {overview && anchor && (
        <OverviewPanel
          overview={overview}
          cards={cards}
          anchor={anchor}
          onRetry={onRetryOverview}
          announce={Boolean(announceOverview)}
          showNote={Boolean(showOverviewNote)}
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
          />
        )}
      </div>
    </>
  );
}

function FilterSummary({
  chips,
  topic,
}: {
  chips: ConditionChip[];
  topic: string | null;
}) {
  const m = useMessages();
  if (chips.length === 0) return null;
  return (
    <div className="conditions" role="group" aria-label={m.appliedFilters}>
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

function visibleChips(search: Search, conditionEditor?: ConditionEditor) {
  const { cards, applied_conditions: applied } = search;
  const appliedChips = applied ? conditionChips(applied) : [];
  const committed = conditionEditor
    ? conditionChips(conditionEditor.state).filter(
        ({ group }) => conditionEditor.tools.ids[group],
      )
    : [];
  // A session edit ID belongs to the committed value, which may differ from
  // the condition applied to the results still on screen.
  const chips = markInferredLanguages(
    (applied ? appliedChips : committed).map((chip) => ({
      ...chip,
      id: committed.some(
        ({ group, value }) => group === chip.group && value === chip.value,
      )
        ? conditionEditor?.tools.ids[chip.group]
        : undefined,
    })),
    cards,
    applied?.language,
  );
  return { chips, appliedCount: appliedChips.length };
}

function resultFilters(
  search: Search,
  sections: ResultSections,
  conditionEditor?: ConditionEditor,
) {
  const { cards, applied_conditions: applied } = search;
  const hasConfirmed = cards.some((item) => item.condition_status === "match");
  const zeroConfirmed = sections.conditioned && !hasConfirmed;
  const { chips, appliedCount } = visibleChips(search, conditionEditor);
  const areaPreference = isAreaPreference(
    applied?.place ?? conditionEditor?.state.place,
  );
  const relaxChoices = chips.flatMap(({ group, label, id }) =>
    id && (group !== "place" || !areaPreference) ? [{ group, label, id }] : [],
  );
  return {
    chips,
    appliedCount,
    relaxChoices,
    showTopic: !conditionEditor && chips.length === 0,
    canRelax: zeroConfirmed || sections.primary.length === 0,
    unconfirmed: zeroConfirmed && cards.length > 0,
  };
}

function ResultFilters({
  search,
  sections,
  filters,
  topic,
  conditionEditor,
  keywordOnly,
}: {
  search: Search;
  sections: ResultSections;
  filters: ReturnType<typeof resultFilters>;
  topic: string | null;
  conditionEditor?: ConditionEditor;
  keywordOnly: boolean;
}) {
  const m = useMessages();
  const { mapArea, unknownLocationCount } = sections;
  const { chips, appliedCount } = filters;
  const applied = search.applied_conditions;
  const locationCount = search.cards.filter(
    (item) => item.condition_parts.place === "match",
  ).length;
  return (
    <>
      {!conditionEditor && <FilterSummary chips={chips} topic={topic} />}
      {conditionEditor && (
        <ConditionToolbar
          {...conditionEditor}
          chips={chips}
          facets={search.facets}
          topic={topic}
          appliedCount={appliedCount}
        />
      )}
      {conditionEditor?.notice}
      {keywordOnly && <p className="result-context">{m.keywordSearchNotice}</p>}
      {mapArea && (
        <p className="result-context">
          {m.mapResultCounts(
            Boolean(applied?.place?.startsWith("bbox:")),
            locationCount,
            unknownLocationCount,
          )}
        </p>
      )}
    </>
  );
}

function ResultFeedback({ overview }: { overview?: OverviewView }) {
  if (overview?.state === "ready" || overview?.state === "loading") return null;
  return <AnswerFeedback />;
}

export function Results({
  sections,
  result,
  report,
  exportSnapshot,
  canExportSnapshot,
  anchor,
  overview,
  onRetryOverview,
  announceOverview,
  showOverviewNote,
  showMore,
  canRestore,
  canCompare,
  isSettled,
  conditionEditor,
  onRelax,
  disabled,
}: {
  sections: ResultSections | undefined;
  result: TurnResult;
  report?: ReportInteraction;
  exportSnapshot?: ResultExportSnapshot | null;
  canExportSnapshot?: (snapshot: ResultExportSnapshot) => boolean;
  anchor?: string;
  overview?: OverviewView;
  onRetryOverview?: () => void;
  announceOverview?: boolean;
  showOverviewNote?: boolean;
  showMore?: boolean;
  canRestore?: boolean;
  canCompare?: boolean;
  isSettled?: boolean;
  onRelax?: () => void;
  disabled?: boolean;
  conditionEditor?: ConditionEditor;
}) {
  if (!result.search || !sections) return null;
  const { cards } = result.search;
  const { label: countLabel, primary } = sections;
  const keywordOnly = result.search.warnings.includes(
    "vector_recall_unavailable",
  );
  const zeroStrong = primary.length === 0;
  const filters = resultFilters(result.search, sections, conditionEditor);
  const topic = result.status === "ok" ? result.state.topic : null;
  const relax = filters.canRelax && (
    <RelaxConditions
      choices={filters.relaxChoices}
      disabled={conditionEditor?.disabled ?? disabled}
      onEdit={conditionEditor?.onEdit}
      onRelax={onRelax}
    />
  );
  return (
    <div className="results">
      {!zeroStrong && relax}
      <ResultHeader
        cards={cards}
        anchor={anchor}
        overview={overview}
        onRetryOverview={onRetryOverview}
        announceOverview={announceOverview}
        showOverviewNote={showOverviewNote}
        primary={primary.length}
        countLabel={countLabel}
        duration={result.timing_ms.total}
        topic={filters.showTopic ? topic : null}
        exportSnapshot={exportSnapshot}
        canExportSnapshot={canExportSnapshot}
      />
      <ResultNotices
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
      />
      <ResultList
        key={anchor}
        cards={cards}
        topic={topic}
        sections={sections}
        applied={result.search.applied_conditions}
        report={report}
        anchor={anchor}
        canCompare={canCompare}
        relax={relax}
        feedback={<ResultFeedback overview={overview} />}
      >
        <ListEnd
          hasCards={cards.length > 0}
          showMore={Boolean(showMore)}
          isSettled={Boolean(isSettled)}
          keywordOnly={keywordOnly}
          conditionEditor={conditionEditor}
        />
      </ResultList>
    </div>
  );
}
