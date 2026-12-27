import type { FocusEvent, ReactNode, RefObject } from "react";
import { Component, useEffect, useId, useMemo, useRef, useState } from "react";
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
import {
  ConditionToolbar,
  finishFirst,
  pickerFacets,
} from "./condition-editor";
import { CoverageTimeline } from "./coverage-timeline";
import type { RestoreAction } from "./earlier-results";
import { FindableGroup } from "./findable-group";
import { makeTopicHighlighter } from "./highlight-topic";
import { useMessages } from "./locale";
import { isAreaPreference } from "./map-area";
import { RelaxConditions } from "./relax-conditions";
import { cardAnchor, ResultCard } from "./result-cards";
import type { AppliedConditions } from "./result-conditions";
import { gaps, resultChips } from "./result-conditions";
import { ConditionChanges, ResultNotices } from "./result-notices";
import type { RevealCard } from "./result-overview";
import { OverviewPanel, WhereToLook } from "./result-overview";
import type { ExpiryWarning } from "./search/expiry";
import type { ResultExportSnapshot } from "./search/export";
import {
  downloadFile,
  ResultExportError,
  serializeCitations,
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
  label,
  children,
  open,
  setOpen,
}: {
  label: string;
  children: ReactNode;
  open: boolean;
  setOpen: (open: boolean) => void;
}) {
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
        {label} <span aria-hidden="true">{open ? "▴" : "▾"}</span>
      </button>
      <FindableGroup
        id={region}
        open={open}
        onFound={() => {
          setOpen(true);
        }}
      >
        {children}
      </FindableGroup>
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

export function ExpiryNotice({
  expiring,
  children,
}: {
  expiring?: ExpiryWarning;
  children?: ReactNode;
}) {
  const m = useMessages();
  if (!expiring) return null;
  return (
    <div
      className={expiring.extended ? "result-extended" : "result-expiry"}
      role="status"
    >
      {expiring.extended ? m.extensionGranted : m.resultsExpiring}
      {expiring.keep && (
        <>
          {" "}
          <button
            type="button"
            aria-disabled={expiring.pending}
            onClick={expiring.keep}
          >
            {m.keepSearch}
          </button>
        </>
      )}
      {expiring.failed && <p>{m.extensionFailed}</p>}
      {expiring.refused && <p>{m.extensionFull}</p>}
      {!expiring.extended && children}
    </div>
  );
}

function closeOnFocusExit({
  currentTarget,
  relatedTarget,
}: FocusEvent<HTMLDetailsElement>) {
  if (!currentTarget.contains(relatedTarget)) currentTarget.open = false;
}

function ExportControls({
  cards,
  snapshot,
  canExport,
  expiring,
}: {
  cards: Card[];
  snapshot: ResultExportSnapshot | null;
  expiring?: ExpiryWarning;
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

  function download(format: "csv" | "json" | "ris") {
    if (!snapshot || !canExport?.(snapshot)) {
      setError("exportUnavailable");
      return;
    }
    try {
      const file =
        format === "ris"
          ? serializeCitations(cards.slice(0, snapshot.items.length), format)
          : serializeResultExport(snapshot, format);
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
        onBlur={closeOnFocusExit}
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
          <button
            type="button"
            disabled={!available || !cards.length}
            onClick={() => {
              download("ris");
            }}
          >
            {m.downloadCitations}
          </button>
          {error && <p role="alert">{m[error]}</p>}
        </div>
      </details>
      {expiring && (
        <ExpiryNotice expiring={expiring}>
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
        </ExpiryNotice>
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
  view,
  editor,
  guarded,
}: {
  view: ResultView;
  editor?: ConditionEditor;
  guarded: SubmitEdit;
}) {
  const m = useMessages();
  const { showMore, isSettled, sections } = view;
  const retryCheck = sections.checkFailed && view.canChoosePlace;
  if ((showMore || retryCheck) && editor) {
    const onEdit = retryCheck ? editor.onEdit : guarded;
    return (
      <button
        type="button"
        className="show-more-results"
        disabled={editor.disabled}
        onClick={() =>
          void onEdit({ op: "repeat" }, (messages) =>
            retryCheck ? messages.retrySearch : messages.loadMoreResults,
          )
        }
      >
        {retryCheck ? m.retrySearch : m.loadMoreResults}
      </button>
    );
  }
  if (!isSettled || sections.incomplete || !view.result.search.cards.length)
    return null;
  return <p className="end-of-list">{m.endOfList}</p>;
}

const MAX_COMPARED_DATASETS = 3;

type Source = Pick<OverviewSentence, "field" | "resource_id"> & {
  id: string;
  citation: string;
};

function sourceForCard(
  id: string,
  rank: number,
  source: Source | undefined,
  link: ResultView["summaryLink"],
) {
  if (!link?.ranks.has(rank)) return {};
  if (!source || source.id !== id) return { summaryHref: link.href };
  return {
    summaryHref: "#" + source.citation,
    field: source.field,
    resource_id: source.resource_id,
  };
}

function ResultList({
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
  ) => {
    const id = cardAnchor(anchor, index + 1);
    return (
      <ResultCard
        key={cards[index].dataset_id}
        card={cards[index]}
        matchTopic={matchTopic}
        report={report}
        rank={index + 1}
        {...sourceForCard(id, index + 1, source, summaryLink)}
        id={id}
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
  };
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
        <MoreResults
          label={sections.moreLabel}
          open={moreOpen}
          setOpen={setMoreOpen}
        >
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

type SummarySpace = {
  overview?: OverviewView;
  panel: RefObject<HTMLDivElement | null>;
  children: ReactNode;
};

// Read the card before React removes the reserved space. A layout effect
// would already see the shorter panel, even without browser scroll anchoring.
class KeepCardInPlace extends Component<SummarySpace> {
  getSnapshotBeforeUpdate(previous: SummarySpace) {
    const { overview } = this.props;
    if (!previous.overview || previous.overview === overview) return null;
    if (overview) {
      if (overview.state !== "failed" || overview.retry) return null;
      // Let someone reading the summary see its failure in the same place.
      const preview =
        this.props.panel.current?.querySelector(".overview-preview");
      if (!preview || preview.getBoundingClientRect().bottom > 0) return null;
    }
    return visibleCard() ?? null;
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
  anchor,
  overview,
  onRetryOverview,
  onRevealCard,
  view,
  topic,
  exportSnapshot,
  canExportSnapshot,
  expiring,
}: {
  anchor: string;
  overview?: OverviewView;
  onRetryOverview?: () => void;
  onRevealCard: RevealCard;
  view: ResultView;
  topic: string | null;
  exportSnapshot?: ResultExportSnapshot | null;
  expiring?: ExpiryWarning;
  canExportSnapshot?: (snapshot: ResultExportSnapshot) => boolean;
}) {
  const m = useMessages();
  const { cards } = view.result.search;
  const { primary, label } = view.sections;
  const duration = view.result.timing_ms.total;
  return (
    <>
      {isValueSearch(view.result) && (
        <WhereToLook cards={cards} sections={view.sections} />
      )}
      {overview && (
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
      {view.result.result_note && (
        <p className="result-context">{view.result.result_note}</p>
      )}
      <div className="result-note">
        <div className="result-overview">
          <span className="result-total">
            <span className="result-count">{primary.length}</span> {label}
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
            cards={cards}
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
  if (!offers) return { choices: available };
  const topicOnlyOffer = offers.find(({ group }) => group === "all");
  const choices = offers.flatMap(({ group, count, example }) => {
    const chip = available.find((item) => item.group === group);
    return chip ? [{ ...chip, count, example }] : [];
  });
  return { choices, topicOnlyOffer };
}

function resultFilters(view: ResultView, conditionEditor?: ConditionEditor) {
  const { result, sections } = view;
  const { search } = result;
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
      sections.canReword &&
      (Boolean(search.filter_suggestions?.length) ||
        sections.primary.length === 0),
    unconfirmed: zeroConfirmed && search.cards.length > 0,
  };
}

function SearchWords({
  words,
}: {
  words: NonNullable<TurnResult["search_words"]>;
}) {
  const m = useMessages();
  const groups = [
    [m.yourWords, [words.your_words]],
    [m.translation, words.translation ? [words.translation] : []],
    [m.alsoLookedFor, words.also_looked_for],
    [m.searchPreferredPlace, words.preferred_place],
  ] as const;
  return (
    <>
      <details className="search-words" onBlur={closeOnFocusExit}>
        <summary
          onKeyDown={(event) => {
            if (event.key === "Escape") {
              const details = event.currentTarget.closest("details");
              if (details) details.open = false;
            }
          }}
        >
          {m.searchWords}
        </summary>
        <div className="result-details">
          <dl>
            {groups.map(([label, forms]) =>
              forms.length ? (
                <div key={label}>
                  <dt>{label}</dt>
                  {forms.map((form) => (
                    <dd key={form} dir="auto">
                      {form}
                    </dd>
                  ))}
                </div>
              ) : null,
            )}
          </dl>
        </div>
      </details>
      {words.translation_unavailable && (
        <p className="result-context">{m.translationUnavailable}</p>
      )}
      {words.missing_phrases.map((phrase) => (
        <p className="result-context" key={phrase}>
          {m.missingPhrase(phrase)}
        </p>
      ))}
    </>
  );
}

function ResultFilters({
  search,
  words,
  sections,
  filters,
  topic,
  conditionEditor,
  onJump,
  children,
}: {
  search: Search;
  words: TurnResult["search_words"];
  sections: ResultSections;
  filters: ReturnType<typeof resultFilters>;
  topic: string | null;
  conditionEditor?: ConditionEditor;
  onJump?: () => void;
  children: ReactNode;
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
          facets={pickerFacets(search)}
          topic={topic}
          appliedCount={appliedCount}
        />
      )}
      <div className="result-disclosures">
        {words && <SearchWords words={words} />}
        {children}
      </div>
      {conditionEditor?.notice}
      {sections.keywordOnly && search.cards.length > 0 && (
        <p className="result-context">{m.keywordSearchNotice}</p>
      )}
      {search.warnings.includes("rerank_fallback") && (
        <p className="result-context">{m.generalOrdering}</p>
      )}
      {counts && <p className="result-context">{counts}</p>}
    </>
  );
}

function ResultFeedback({ overview }: { overview?: OverviewView }) {
  if (overview && overview.state !== "failed") return null;
  return <AnswerFeedback />;
}

function MissingDataset({ view, email }: { view: ResultView; email?: string }) {
  const m = useMessages();
  if (view.sections.incomplete) return null;
  const link = missingDatasetLink(view.result.search, email);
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
  undo,
  conditionEditor,
  onRelax,
  disabled,
}: {
  operatorEmail?: string;
  report?: ReportInteraction;
  exportSnapshot?: ResultExportSnapshot | null;
  expiring?: ExpiryWarning;
  canExportSnapshot?: (snapshot: ResultExportSnapshot) => boolean;
  anchor: string;
  overview?: OverviewView;
  onRetryOverview?: () => void;
  view: ResultView;
  canRestore?: boolean;
  undo?: RestoreAction;
  onRelax?: () => void;
  disabled?: boolean;
  conditionEditor?: ConditionEditor;
}) {
  const { result, sections } = view;
  const [moreOpen, setMoreOpen] = useState(false);
  const panel = useRef<HTMLDivElement>(null);
  const { cards } = result.search;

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
  function revealCard(
    id: string,
    sentence?: OverviewSentence,
    citation?: string,
  ) {
    const { field, resource_id } = sentence ?? {};
    const card = document.getElementById(id);
    if (!card || !panel.current?.contains(card)) return;
    const group = card.closest<HTMLDetailsElement>(".result-card details");
    if (group) group.open = true;
    flushSync(() => {
      if (!moreOpen && card.closest(".more-results")) setMoreOpen(true);
      setSource(citation ? { id, field, resource_id, citation } : undefined);
      if (field === "description")
        card
          .querySelector<HTMLButtonElement>(
            ':scope > .description-toggle[aria-expanded="false"]',
          )
          ?.click();
    });
    if (!citation) {
      card.focus();
      return;
    }
    const preview =
      resource_id && field === "filename"
        ? ".resource-context:has([data-source-field=filename]) > details:first-of-type"
        : ".resource-context details:has([data-source-field])";
    for (const details of card.querySelectorAll<HTMLDetailsElement>(preview))
      details.open = true;
    card.focus({ preventScroll: true });
  }

  function jumpToFirstCard() {
    // Commit the closed editor before scrolling to the card. If every
    // result is folded, reveal the first section in the same update.
    flushSync(() => {
      if (sections.primary.length === 0) setMoreOpen(true);
    });
    panel.current?.querySelector<HTMLElement>(".result-card")?.focus();
  }

  const filters = resultFilters(view, conditionEditor);
  const topic = result.status === "ok" ? result.state.topic : null;
  const guarded: SubmitEdit = async (edit, label) => {
    if (!conditionEditor) return false;
    if (edit.op !== "topic_only" && finishFirst(panel.current)) return false;
    return conditionEditor.onEdit(edit, label);
  };
  const relax = filters.canRelax && (
    <RelaxConditions
      {...filters.relaxChoices}
      sections={sections}
      topic={topic}
      disabled={conditionEditor?.disabled ?? disabled}
      onEdit={conditionEditor && guarded}
      onRelax={onRelax}
    />
  );
  return (
    <div className="results" ref={panel}>
      <KeepCardInPlace overview={overview} panel={panel}>
        <ResultHeader
          anchor={anchor}
          overview={overview}
          onRetryOverview={onRetryOverview}
          onRevealCard={revealCard}
          view={view}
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
      <ConditionChanges
        result={result}
        className="result-context"
        undo={undo}
      />
      <ResultFilters
        search={result.search}
        words={result.search_words}
        sections={sections}
        filters={filters}
        topic={topic}
        conditionEditor={conditionEditor}
        onJump={cards.length ? jumpToFirstCard : undefined}
      >
        <CoverageTimeline
          key={anchor}
          {...{ cards, anchor }}
          reveal={revealCard}
        />
      </ResultFilters>
      {relax}
      <ResultList
        key={anchor}
        cards={cards}
        topic={topic}
        words={result.search_words}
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
        <ListEnd view={view} editor={conditionEditor} guarded={guarded} />
      </ResultList>
      <MissingDataset view={view} email={operatorEmail} />
    </div>
  );
}
