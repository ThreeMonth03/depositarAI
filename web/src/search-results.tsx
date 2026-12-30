import type { ReactNode } from "react";
import { useEffect, useRef, useState } from "react";
import { flushSync } from "react-dom";

import type {
  ConditionEditor as EditorOptions,
  OverviewSentence,
  ReportInteraction,
  SearchState,
  TurnResult,
} from "./api/endpoints";
import { withReference } from "./api/errors";
import type { SubmitEdit } from "./condition-editor";
import { focusPendingFilter, pickerFacets } from "./condition-editor";
import { ConditionToolbar } from "./condition-toolbar";
import { CoverageTimeline } from "./coverage-timeline";
import { DownloadShare } from "./download-share";
import type { RestoreAction } from "./earlier-results";
import { localize, useMessages } from "./locale";
import { RelaxConditions, type Reword } from "./relax-conditions";
import { ResultList, type Source } from "./result-list";
import { ConditionChanges, ResultNotices } from "./result-notices";
import type { RevealCard } from "./result-overview";
import { OverviewPanel, WhereToLook } from "./result-overview";
import type { ExpiryWarning } from "./search/expiry";
import type { ResultExportSnapshot } from "./search/export";
import type { OverviewView } from "./search/messages";
import { missingDatasetLink } from "./search/missing-dataset-link";
import { type Count, countAnswer, isValueSearch } from "./search/notices";
import { mapCounts, type ResultSections } from "./search/result-sections";
import type { SearchLink } from "./search/search-link";
import type { ResultView } from "./search/turn-views";
import { SearchButton } from "./search-button";
import { AnswerFeedback } from "./search-feedback";
import { KeepListInPlace, useSummarySpace } from "./summary-space";

type ConditionEditor = {
  removedBox?: string;
  state: SearchState;
  tools: EditorOptions;
  disabled: boolean;
  filterWait: number;
  notice?: ReactNode;
  onEdit: SubmitEdit;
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
  const retryCheck = sections.checkFailed && view.isLatestReply;
  if (!editor || !(showMore || retryCheck)) return null;
  return (
    <SearchButton
      className="pill list-end"
      disabled={editor.disabled}
      onClick={() =>
        void guarded({ op: "repeat" }, (messages) =>
          retryCheck ? messages.retrySearch : messages.loadMoreResults,
        )
      }
    >
      {retryCheck ? m.retrySearch : m.loadMoreResults}
    </SearchButton>
  );
}

function CountHeading({ children }: { children: ReactNode }) {
  // It takes the focus if a summary doesn't come.
  return (
    <h3 className="result-total" tabIndex={-1}>
      {children}
    </h3>
  );
}

/** The answer to "how many", and what was counted. */
export function CountAnswer({ total, rule }: Count) {
  return (
    <>
      <CountHeading>{total}</CountHeading>
      {rule && <p className="count-rule">{rule}</p>}
    </>
  );
}

function ResultCount({
  answer,
  sections,
}: {
  answer?: Count;
  sections: ResultSections;
}) {
  const { farLabel, primary, suffix, emptyWords } = sections;
  if (answer) return <CountAnswer {...answer} />;
  if (farLabel) return <CountHeading>{farLabel}</CountHeading>;
  if (primary.length)
    return (
      <CountHeading>
        <span className="result-count">{primary.length}</span> {suffix}
      </CountHeading>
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
  onReword,
  editLocked,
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
  onReword?: Reword;
  editLocked?: boolean;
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
  const relax = sections.canReword && (
    <RelaxConditions
      {...filters.relaxChoices}
      sections={sections}
      topic={topic}
      disabled={disabled}
      onEdit={conditionEditor && guarded}
      onReword={onReword}
      editLocked={editLocked}
      editQuestion={view.editQuestion}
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
        editor={view.isLatestReply ? conditionEditor : undefined}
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
