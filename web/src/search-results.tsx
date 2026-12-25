import type { ReactNode } from "react";
import { useId, useRef, useState } from "react";

import type {
  ConditionEditor as EditorOptions,
  ReportInteraction,
  SearchState,
  TurnResult,
} from "./api/endpoints";
import type { SubmitEdit } from "./condition-editor";
import { ConditionToolbar, RelaxConditions } from "./condition-editor";
import { useMessages } from "./locale";
import { isAreaPreference } from "./map-area";
import { cardAnchor, ResultCard } from "./result-cards";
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
import { conditionsApplied, resultSections } from "./search/summary";
import { AnswerFeedback } from "./search-feedback";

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
  conditionEditor,
}: {
  hasCards: boolean;
  showMore: boolean;
  isSettled: boolean;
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
  return isSettled && hasCards ? (
    <p className="end-of-list">{m.endOfList}</p>
  ) : null;
}

export function Results({
  result,
  report,
  exportSnapshot,
  canExportSnapshot,
  anchor,
  overview,
  onRetryOverview,
  showOverviewNote = false,
  showMore = false,
  canRestore = false,
  isSettled = false,
  conditionEditor,
  onRelax,
  disabled,
}: {
  result: TurnResult;
  report?: ReportInteraction;
  exportSnapshot?: ResultExportSnapshot | null;
  canExportSnapshot?: (snapshot: ResultExportSnapshot) => boolean;
  anchor?: string;
  overview?: OverviewView;
  onRetryOverview?: () => void;
  showOverviewNote?: boolean;
  showMore?: boolean;
  canRestore?: boolean;
  isSettled?: boolean;
  onRelax?: () => void;
  disabled?: boolean;
  conditionEditor?: ConditionEditor;
}) {
  const m = useMessages();
  if (!result.search) return null;
  const { cards } = result.search;
  const sections = resultSections(
    result.search,
    result.comparison_visible_count,
  );
  const {
    label: countLabel,
    mapArea,
    relevant,
    unknownLocationCount,
  } = sections;
  const applied = result.search.applied_conditions;
  const keywordOnly = result.search.warnings.includes(
    "vector_recall_unavailable",
  );
  const filtered = conditionsApplied(result.search);
  const hasConfirmed = cards.some((item) => item.condition_status === "match");
  const unconfirmed = filtered && cards.length > 0 && !hasConfirmed;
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
  const topic = result.status === "ok" ? result.state.topic : null;
  const zeroConfirmed = !hasConfirmed && filtered;
  const areaPreference = isAreaPreference(
    applied?.place ?? conditionEditor?.state.place,
  );
  const relaxChoices = chips.flatMap(({ group, label, id }) =>
    id && (group !== "place" || !areaPreference) ? [{ group, label, id }] : [],
  );
  const renderCard = (
    index: number,
    heading: "h3" | "h4",
    duplicates?: ReactNode,
  ) => (
    <ResultCard
      key={cards[index].dataset_id}
      card={cards[index]}
      report={report}
      rank={index + 1}
      id={anchor && cardAnchor(anchor, index + 1)}
      applied={applied}
      weak={relevant !== null && index >= relevant}
      duplicates={duplicates}
      heading={heading}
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
  const relax = (zeroConfirmed || zeroStrong) && (
    <RelaxConditions
      choices={relaxChoices}
      disabled={conditionEditor?.disabled ?? disabled}
      onEdit={conditionEditor?.onEdit}
      onRelax={onRelax}
    />
  );
  const feedback = overview?.state !== "ready" &&
    overview?.state !== "loading" && <AnswerFeedback />;
  const locationCount = cards.filter(
    (item) => item.condition_parts.place === "match",
  ).length;
  return (
    <div className="results">
      {!zeroStrong && relax}
      {overview && anchor && (
        <OverviewPanel
          overview={overview}
          cards={result.search.cards}
          anchor={anchor}
          onRetry={onRetryOverview}
          showNote={showOverviewNote}
        />
      )}
      <div className="result-note">
        <div className="result-overview">
          <span className="result-total">
            <span className="result-count">{primary.length}</span> {countLabel}
            {result.timing_ms.total !== undefined && (
              <span className="result-duration">
                {m.resultDuration(result.timing_ms.total / 1000)}
              </span>
            )}
          </span>
          {topic && !conditionEditor && chips.length === 0 && (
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
      <ResultNotices
        result={result}
        unconfirmed={unconfirmed}
        canRestore={canRestore}
      />
      <ConditionChanges result={result} className="result-context" />
      {!conditionEditor && chips.length > 0 && (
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
      )}
      {conditionEditor && (
        <ConditionToolbar
          {...conditionEditor}
          chips={chips}
          facets={result.search.facets}
          topic={topic}
          appliedCount={appliedChips.length}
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
          {zeroStrong && feedback}
        </MoreResults>
      )}
      <ListEnd
        hasCards={cards.length > 0}
        showMore={showMore}
        isSettled={isSettled && !keywordOnly}
        conditionEditor={conditionEditor}
      />
      {!zeroStrong && feedback}
    </div>
  );
}
