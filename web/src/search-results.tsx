import type { ReactNode, RefObject } from "react";
import {
  Component,
  useEffect,
  useId,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { flushSync } from "react-dom";

import type {
  Card,
  ConditionEditor as EditorOptions,
  OverviewSentence,
  ReportInteraction,
  SearchState,
  TurnResult,
} from "./api/endpoints";
import { withReference } from "./api/errors";
import { CardDetails } from "./card-details";
import { CompareChoice, Comparison } from "./comparison";
import type { SubmitEdit } from "./condition-editor";
import { focusPendingFilter, pickerFacets } from "./condition-editor";
import { ConditionToolbar } from "./condition-toolbar";
import { CoverageTimeline } from "./coverage-timeline";
import { DownloadShare } from "./download-share";
import type { RestoreAction } from "./earlier-results";
import { FindableGroup } from "./findable-group";
import { FoldoutLabel } from "./foldout-label";
import { makeTopicHighlighter } from "./highlight-topic";
import { localize, useMessages } from "./locale";
import { RelaxConditions } from "./relax-conditions";
import { cardAnchor, ResultCard } from "./result-cards";
import type { AppliedConditions } from "./result-conditions";
import { ConditionChanges, ResultNotices } from "./result-notices";
import type { RevealCard } from "./result-overview";
import { OverviewPanel, WhereToLook } from "./result-overview";
import type { ExpiryWarning } from "./search/expiry";
import type { ResultExportSnapshot } from "./search/export";
import type { OverviewView } from "./search/messages";
import { missingDatasetLink } from "./search/missing-dataset-link";
import { countAnswer, isValueSearch } from "./search/notices";
import { mapCounts, type ResultSections } from "./search/result-sections";
import type { SearchLink } from "./search/search-link";
import type { ResultView } from "./search/turn-views";
import { AnswerFeedback } from "./search-feedback";

/** The rest of the list. It is folded only below a list that fits. */
function MoreResults({
  children,
  after,
  open,
  setOpen,
}: {
  children: ReactNode;
  after: ReactNode;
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
        <span className="disclosure-caret" aria-hidden="true">
          ▾
        </span>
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
  const { showMore, sections } = view;
  const retryCheck = sections.checkFailed && view.canChoosePlace;
  if (!editor || !(showMore || retryCheck)) return null;
  return (
    <button
      type="button"
      className="pill list-end"
      disabled={editor.disabled}
      onClick={() =>
        void guarded({ op: "repeat" }, (messages) =>
          retryCheck ? messages.retrySearch : messages.loadMoreResults,
        )
      }
    >
      {retryCheck ? m.retrySearch : m.loadMoreResults}
    </button>
  );
}

type Source = Pick<OverviewSentence, "field" | "resource_id"> & {
  id: string;
  citation: string;
};

/** Only the card that a citation has just opened leads back to it. */
function sourceForCard(id: string, source: Source | undefined) {
  if (source?.id !== id) return {};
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
        {...sourceForCard(id, summaryLink && source)}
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
  const { folds, nothingClose } = sections;
  const others = (folds || nothingClose) && (
    <OtherResults sections={sections} render={renderSection} />
  );
  return (
    <>
      {renderSection(sections.primary, "h3")}
      {folds ? (
        <MoreResults open={moreOpen} setOpen={setMoreOpen} after={children}>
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

type SummarySpace = {
  overview?: OverviewView;
  reserved: boolean;
  panel: RefObject<HTMLDivElement | null>;
  children: ReactNode;
};

const canHover = () => window.matchMedia("(hover: hover)").matches;

// Read the place of the list before React removes the reserved space. A layout
// effect would already see the shorter panel, even without browser scroll
// anchoring.
class KeepListInPlace extends Component<SummarySpace> {
  getSnapshotBeforeUpdate(previous: SummarySpace) {
    const { overview, reserved, panel } = this.props;
    const gone = previous.overview && !overview;
    if (!gone && !(previous.reserved && !reserved)) return null;
    // Let someone who reads the summary, or that there is none, go on there.
    return overview && isRead(panel.current) ? null : this.top();
  }

  componentDidUpdate(
    _previous: SummarySpace,
    _state: unknown,
    before: number | null,
  ) {
    if (before !== null) window.scrollBy(0, this.top() - before);
  }

  /** The line with the count is the first thing below the summary. */
  top() {
    const count = this.props.panel.current?.querySelector(".result-note");
    return count?.getBoundingClientRect().top ?? 0;
  }

  render() {
    return this.props.children;
  }
}

/** Whether something else would come under the pointer if the list moved. */
const isInUse = (list: Element, space: Element) =>
  // Nobody knows where a finger comes down next.
  !canHover() || (list.matches(":hover") && !space.matches(":hover"));

/** The files to look at stand in a box of the same class above the summary. */
const summaryPlace = ".overview[data-reserved]";

/** Whether the summary is on the screen, and nobody uses the list. */
function isRead(list: Element | null) {
  const space = list?.querySelector(summaryPlace);
  if (!list || !space) return false;
  return space.getBoundingClientRect().bottom > 0 && !isInUse(list, space);
}

/** How much of the place for the summary is empty below its text. */
function emptyPlace(space: Element) {
  const text = space.querySelector(".overview-preview");
  const footer = space.querySelector(".overview-footer");
  if (!text || !footer) return undefined;
  const { paddingBlockEnd } = getComputedStyle(space);
  const end =
    space.getBoundingClientRect().bottom - parseFloat(paddingBlockEnd);
  const height = end - footer.getBoundingClientRect().bottom;
  const line = text.querySelector(".overview-text") ?? text;
  const lines = height / parseFloat(getComputedStyle(line).lineHeight);
  return { height, lines };
}

type Wait = (space: Element, list: Element, done: () => void) => () => void;

const untilPointerLeaves: Wait = (space, list, done) => {
  list.addEventListener("pointerleave", done);
  space.addEventListener("pointerenter", done);
  return () => {
    list.removeEventListener("pointerleave", done);
    space.removeEventListener("pointerenter", done);
  };
};

const untilOutOfSight: Wait = (space, _list, done) => {
  const sight = new IntersectionObserver(([{ isIntersecting }]) => {
    if (!isIntersecting) done();
  });
  sight.observe(space);
  return () => {
    sight.disconnect();
  };
};

/** What the rest of this place has to wait for before it goes. */
function reasonToWait(
  space: Element,
  list: Element,
  empty: ReturnType<typeof emptyPlace>,
) {
  if (!isInUse(list, space)) return undefined;
  // What is above the list can come down instead.
  if (empty && window.scrollY >= empty.height) return undefined;
  if (canHover()) return untilPointerLeaves;
  // An empty place is worse than a list that moves once.
  return empty && untilOutOfSight;
}

/**
 * Keep the place of a summary that is being written. When it is shorter than
 * its place, or there is none, give the rest back.
 */
function useSummarySpace(
  overview: OverviewView | undefined,
  panel: RefObject<HTMLDivElement | null>,
) {
  const loading = overview?.state === "loading";
  const [reserved, setReserved] = useState(loading);
  if (loading && !reserved) setReserved(true);
  useLayoutEffect(() => {
    const list = panel.current;
    const space = list?.querySelector(summaryPlace);
    if (loading || !reserved || !list || !space) return undefined;
    const empty = emptyPlace(space);
    if (empty && empty.lines <= 1.1) return undefined;
    const release = () => {
      setReserved(false);
    };
    const wait = reasonToWait(space, list, empty);
    if (wait) return wait(space, list, release);
    release();
    return undefined;
  }, [loading, reserved, panel]);
  return reserved;
}

function ResultCount({
  answer,
  sections,
}: {
  answer: string;
  sections: ResultSections;
}) {
  const { farLabel, primary, suffix, emptyWords } = sections;
  const label = answer || farLabel;
  if (label) return <h3 className="result-total">{label}</h3>;
  if (primary.length)
    return (
      <h3 className="result-total">
        <span className="result-count">{primary.length}</span> {suffix}
      </h3>
    );
  return emptyWords ? <p dir="auto">{emptyWords}</p> : null;
}

function ResultHeader({
  anchor,
  overview,
  onRetryOverview,
  onRevealCard,
  reserved,
  view,
  link,
  exportSnapshot,
  canExportSnapshot,
  expiring,
}: {
  anchor: string;
  overview?: OverviewView;
  onRetryOverview?: () => void;
  onRevealCard: RevealCard;
  reserved: boolean;
  view: ResultView;
  link?: SearchLink;
  exportSnapshot?: ResultExportSnapshot | null;
  expiring?: ExpiryWarning;
  canExportSnapshot?: (snapshot: ResultExportSnapshot) => boolean;
}) {
  const m = useMessages();
  const { cards } = view.result.search;
  const answer = countAnswer(view.result, m.notices);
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
          reserved={reserved}
        />
      )}
      {view.result.result_note && (
        <p className="result-context">{view.result.result_note}</p>
      )}
      <div className="result-note">
        {/* The answer of an earlier count stands above its folded list. */}
        {(view.current || !answer) && (
          <ResultCount answer={answer} sections={view.sections} />
        )}
        {exportSnapshot !== undefined && (
          <DownloadShare
            cards={cards}
            snapshot={exportSnapshot}
            canExport={canExportSnapshot}
            link={link}
            overview={overview}
            expiring={expiring}
          />
        )}
      </div>
    </>
  );
}

type Search = NonNullable<TurnResult["search"]>;

type Words = NonNullable<TurnResult["search_words"]>;

function SearchWords({ words }: { words: Words }) {
  const m = useMessages();
  const groups = [
    [m.yourWords, [words.your_words]],
    [m.translation, words.translation ? [words.translation] : []],
    [m.alsoLookedFor, words.also_looked_for],
    [m.searchPreferredPlace, words.preferred_place],
  ] as const;
  return (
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
  );
}

/** What the search did not do, or did in another way. */
function SearchLimits({
  search,
  words,
  sections,
}: {
  search: Search;
  words: TurnResult["search_words"];
  sections: ResultSections;
}) {
  const m = useMessages();
  const lines = [
    words?.translation_unavailable && m.translationUnavailable,
    ...(words?.missing_phrases ?? []).map(m.missingPhrase),
    sections.keywordOnly && search.cards.length > 0 && m.keywordSearchNotice,
    search.warnings.includes("rerank_fallback") && m.generalOrdering,
    mapCounts(search, sections),
  ];
  return lines.map(
    (line) =>
      line && (
        <p className="result-context" key={line}>
          {line}
        </p>
      ),
  );
}

function ResultFilters({
  result: { search, search_words: words },
  sections,
  filters,
  conditionEditor,
  anchor,
  reveal,
  onJump,
}: {
  result: ResultView["result"];
  sections: ResultSections;
  filters: ResultView["filters"];
  conditionEditor?: ConditionEditor;
  anchor: string;
  reveal: (id: string) => void;
  onJump?: () => void;
}) {
  const { cards } = search;
  const panels = [
    ...(words
      ? [
          {
            name: "searchWords" as const,
            content: <SearchWords words={words} />,
          },
        ]
      : []),
    ...(cards.length > 1
      ? [
          {
            name: "periods" as const,
            content: <CoverageTimeline {...{ cards, anchor, reveal }} />,
          },
        ]
      : []),
  ];
  return (
    <>
      <ConditionToolbar
        editing={conditionEditor}
        onJump={onJump}
        chips={filters.chips}
        facets={pickerFacets(search)}
        topic={filters.topic}
        appliedCount={filters.appliedCount}
        panels={panels}
      />
      {conditionEditor?.notice}
      <SearchLimits {...{ search, words, sections }} />
    </>
  );
}

function ResultFeedback({ overview }: { overview?: OverviewView }) {
  // It has its own place in a summary, which can still come.
  if (overview?.state === "loading" || overview?.state === "ready") return null;
  return <AnswerFeedback />;
}

/** Let a visitor ask the operator about this list. */
function ListQuestion({ view, email }: { view: ResultView; email?: string }) {
  const m = useMessages();
  const { sections, requestId, result } = view;
  if (sections.partFailed && requestId && result.search.cards.length > 0)
    return (
      <p className="result-context">
        {localize(withReference(m.partFailed, requestId), m)}
      </p>
    );
  if (sections.incomplete) return null;
  const link = missingDatasetLink(result.search, email, requestId);
  return link ? (
    <p className="result-context">
      <a className="text-action" href={link}>
        {m.missingDataset}
      </a>
    </p>
  ) : null;
}

/** Whether the closed card hides or cuts the source of a sentence. */
function hidesSource(card: HTMLElement) {
  const source = card.querySelector("[data-source-field]");
  const text = source?.closest(".card-text");
  return (
    Boolean(source?.closest("[hidden]")) ||
    (text ? text.scrollHeight > text.clientHeight : false)
  );
}

function revealPreviews(card: HTMLElement, filename: boolean) {
  const marks = card.querySelectorAll(".resource-context [data-source-field]");
  for (const mark of marks) {
    const details = filename
      ? mark.closest(".resource-context")?.querySelector("details")
      : mark.closest("details");
    if (details) details.open = true;
  }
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
  link,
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
  link?: SearchLink;
  canRestore?: boolean;
  undo?: RestoreAction;
  onRelax?: (edited?: string) => void;
  disabled?: boolean;
  conditionEditor?: ConditionEditor;
}) {
  const { result, sections } = view;
  const [moreOpen, setMoreOpen] = useState(false);
  const panel = useRef<HTMLDivElement>(null);
  const reserved = useSummarySpace(overview, panel);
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
    });
    if (!citation) {
      card.focus();
      return;
    }
    if (hidesSource(card))
      flushSync(() => {
        card
          .querySelector<HTMLButtonElement>(
            ':scope > .card-toggle[aria-expanded="false"]',
          )
          ?.click();
      });
    revealPreviews(card, Boolean(resource_id) && field === "filename");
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

  const { filters } = view;
  const topic = result.status === "ok" ? result.state.topic : null;
  const guarded: SubmitEdit = async (edit, label) => {
    if (!conditionEditor) return false;
    // Removing every filter settles the chosen one as well.
    if (edit.op !== "topic_only" && focusPendingFilter(panel.current))
      return false;
    return conditionEditor.onEdit(edit, label);
  };
  const relax = view.canRelax && (
    <RelaxConditions
      {...filters.relaxChoices}
      sections={sections}
      topic={topic}
      disabled={conditionEditor?.disabled ?? disabled}
      onEdit={conditionEditor && guarded}
      onRelax={onRelax}
      editOmissions={view.editOmissions}
      unquotedQuestion={view.unquotedQuestion}
    />
  );
  return (
    <div className="results" ref={panel}>
      <KeepListInPlace overview={overview} reserved={reserved} panel={panel}>
        <ResultHeader
          anchor={anchor}
          overview={overview}
          onRetryOverview={onRetryOverview}
          onRevealCard={revealCard}
          reserved={reserved}
          view={view}
          link={link}
          exportSnapshot={exportSnapshot}
          canExportSnapshot={canExportSnapshot}
          expiring={expiring}
        />
      </KeepListInPlace>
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
        result={result}
        sections={sections}
        filters={filters}
        conditionEditor={conditionEditor}
        anchor={anchor}
        reveal={revealCard}
        onJump={cards.length ? jumpToFirstCard : undefined}
      />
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
      <ListQuestion view={view} email={operatorEmail} />
    </div>
  );
}
