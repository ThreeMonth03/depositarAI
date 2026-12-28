import type { Dispatch, ReactNode, SetStateAction } from "react";
import { Fragment, useEffect, useLayoutEffect, useRef } from "react";

import { withReference } from "./api/errors";
import { inDistress } from "./api/turn";
import type { SubmitEdit } from "./condition-editor";
import { CopyCurrentSearch, topicLink } from "./copy-link";
import { HelpLines, HelpNote, helpText, searchHasHelp } from "./crisis-lines";
import {
  describeSearch,
  EarlierResults,
  RestoreSearch,
  ViewResults,
} from "./earlier-results";
import { shortQuery } from "./graphemes";
import { localize, useMessages } from "./locale";
import type { Messages } from "./locale-zh-tw";
import { loadLaterParts } from "./preload";
import { conditionChanges, shortConditionList } from "./result-conditions";
import { omittedConditionNames, TurnNotice } from "./result-notices";
import type { ExpiryWarning } from "./search/expiry";
import type { ResultExportSnapshot } from "./search/export";
import type { SearchMessage } from "./search/messages";
import { hasNoticeCode, renderNotice } from "./search/notices";
import { mapCounts, type ResultSections } from "./search/result-sections";
import type { ResultView, selectTurns } from "./search/turn-views";
import { undoTarget } from "./search/turn-views";
import { AnswerFeedback, FeedbackProvider } from "./search-feedback";
import { ExpiryNotice, Results } from "./search-results";

function copyControls(
  source: SearchMessage,
  { messages, latest, latestResult }: TranscriptProps["turns"],
  helpReply?: SearchMessage,
  literal?: boolean,
) {
  const first = messages[0];
  if (source === first) return topicLink(source, messages[1]);
  if (literal) return topicLink(source, messages[messages.indexOf(source) + 1]);
  if (source !== latestResult || helpReply || inDistress(latest?.result))
    return null;
  if (searchHasHelp(source)) return null;
  return source.result?.status === "ok" ? (
    <CopyCurrentSearch result={source.result} />
  ) : null;
}

function topicOf(message?: SearchMessage) {
  return (message?.savedSearch ?? message?.result)?.state.topic;
}

/** A visitor can send this reference to ask what went wrong. */
function forOperator(
  text: string,
  { result, requestId }: SearchMessage,
  m: Messages,
) {
  // The logs have no line about a message of distress.
  if (!text || inDistress(result)) return text;
  return localize(withReference(text, requestId), m);
}

function turnText(
  source: SearchMessage,
  earlier: SearchMessage | undefined,
  m: ReturnType<typeof useMessages>,
  view?: ResultView,
) {
  const topic = topicOf(earlier);
  if (topic) return m.earlierSearchQuestion(topic);
  if (view) {
    const { checkFailed, emptyMessage } = view.sections;
    return checkFailed ? forOperator(emptyMessage, source, m) : emptyMessage;
  }
  if (!source.result) return localize(source.localizedText ?? source.text, m);
  const text = renderNotice(source.result.message, m.notices);
  return source.result.status === "ok" ? text : forOperator(text, source, m);
}

function ResultNavigation({ view }: { view: ResultView }) {
  const m = useMessages();
  return (
    <>
      {view.summaryLink && <a href={view.summaryLink.href}>{m.goToOverview}</a>}
      {view.previousId && (
        <ViewResults id={view.previousId}>{m.viewPrevious}</ViewResults>
      )}
      {view.nextId && <ViewResults id={view.nextId}>{m.viewNext}</ViewResults>}
    </>
  );
}

function TurnHeading({
  source,
  current,
  view,
  headingControls,
}: {
  source: SearchMessage;
  current: boolean;
  view?: ResultView;
  headingControls: ReactNode;
}) {
  const m = useMessages();
  const state = (source.savedSearch ?? source.result)?.state;
  // The live count already names the added, removed and retained filters.
  const detail = source.result?.changes
    ? state?.topic
    : state && describeSearch(state, m.listSeparator);
  const heading = useRef<HTMLHeadingElement>(null);
  // Scroll to the answer before the browser paints it, so that nothing jumps.
  useLayoutEffect(() => {
    if (current && document.activeElement === document.body)
      heading.current?.focus();
  }, [current]);
  return (
    <div className="turn-header">
      <h2 className="message-label turn-heading" tabIndex={-1} ref={heading}>
        {headingLabel(source, m)}
        {detail && <span className="sr-only">{m.headingDetail(detail)}</span>}
      </h2>
      {view && <ResultNavigation view={view} />}
      {headingControls}
    </div>
  );
}

function searchAnnouncement(
  result: ResultView["result"],
  m: Messages,
  sections: ResultSections,
) {
  const count = sections.emptyMessage
    ? m.turnComplete(sections.emptyMessage)
    : m.turnFound(sections.countLabel);
  const omitted = omittedConditionNames(result);
  const warning = omitted.length
    ? m.sentenceEnd(m.filtersOmitted(shortConditionList(omitted)))
    : "";
  return [count, warning, mapCounts(result.search, sections)]
    .filter(Boolean)
    .join(" ");
}

function announcementFor(
  latest: SearchMessage,
  m: Messages,
  view?: ResultView,
) {
  const result = latest.result;
  if (view) return searchAnnouncement(view.result, m, view.sections);
  if (result?.status === "clarification_required")
    return m.turnConditionsUnapplied(renderNotice(result.message, m.notices));
  if (inDistress(result)) return helpText(m);
  if (result?.catalog_count) return renderNotice(result.message, m.notices);
  return result?.quotes ? m.turnQuotes(result.quotes.length) : m.turnNewReply;
}

function expansionLabel(source: SearchMessage, m: Messages) {
  return source.expandedResults === "added"
    ? m.moreResultsLoaded
    : m.resultsUpdated;
}

function announce(
  { announcing: latest, results }: TranscriptProps["turns"],
  m: Messages,
) {
  if (latest?.role !== "assistant") return "";
  const view = results.get(latest.id);
  const text = announcementFor(latest, m, view);
  // The new list can have the same number of strong matches.
  if (latest.expandedResults)
    return `${m.sentenceEnd(expansionLabel(latest, m))} ${text}`;
  if (!latest.result) return text;
  return `${text} ${conditionChanges(latest.result)}`.trim();
}

function headingLabel(source: SearchMessage, m: Messages) {
  if (source.savedSearch) return m.earlierSearch;
  if (source.result?.search) return m.turnResults;
  if (source.result?.status === "clarification_required")
    return m.turnClarification;
  return m.turnReply;
}

type Actions = {
  disabled: boolean;
  fillQuery: (text: string, exact?: boolean, phrase?: string) => void;
  searchInstead: (text: string) => Promise<boolean>;
  searchAnyway: (text: string, token: string) => Promise<boolean>;
};

function EditQuestion({
  question,
  disabled,
  fillQuery,
  refused = false,
}: Pick<Actions, "disabled" | "fillQuery"> & {
  question: string;
  refused?: boolean;
}) {
  const m = useMessages();
  return (
    <button
      type="button"
      className={refused ? "primary-action" : "edit-question"}
      disabled={disabled}
      onClick={() => {
        fillQuery(question);
      }}
    >
      {refused ? m.editQuestion : m.editThisQuestion}
    </button>
  );
}

function ReplyActions({
  source,
  previous,
  disabled,
  fillQuery,
  searchInstead,
  searchAnyway,
}: Actions & { source: SearchMessage; previous: SearchMessage }) {
  const m = useMessages();
  const result = source.result;
  if (!result) return null;
  const override = previous.role === "user" && result.search_anyway;
  const offTopic =
    result.status === "rejected" && hasNoticeCode(result.message, "off_topic");
  return (
    <>
      {result.answer && (
        <div className="notice-actions">
          <button
            type="button"
            className="search-anyway"
            disabled={disabled}
            onClick={() => void searchInstead(previous.text)}
          >
            {m.searchInstead}
          </button>
        </div>
      )}
      {(offTopic || override) && (
        <div className="notice-actions">
          {offTopic && (
            <EditQuestion
              refused
              question={previous.text}
              disabled={disabled}
              fillQuery={fillQuery}
            />
          )}
          {override && (
            <button
              type="button"
              className="search-anyway"
              disabled={disabled}
              onClick={() => void searchAnyway(previous.text, override)}
            >
              {inDistress(result)
                ? m.lookingForDatasets
                : m.searchAnyway(shortQuery(previous.text))}
            </button>
          )}
        </div>
      )}
    </>
  );
}

function TurnLabel({
  source,
  current,
  view,
  headingControls,
}: {
  source: SearchMessage;
  current: boolean;
  view?: ResultView;
  headingControls: ReactNode;
}) {
  const m = useMessages();
  if (source.role === "assistant")
    return <TurnHeading {...{ source, current, view, headingControls }} />;
  return source.text ? (
    <div className="message-label">{m.yourSearch}</div>
  ) : null;
}

function TurnBody({
  source,
  view,
  current,
  earlier,
  restore,
  headingControls,
  controls,
  showHelpNote,
  hasEarlierResults,
  disabled,
  editConditions,
}: {
  source: SearchMessage;
  view?: ResultView;
  current: boolean;
  earlier?: SearchMessage;
  restore: boolean;
  headingControls?: ReactNode;
  controls?: ReactNode;
  showHelpNote: boolean;
  hasEarlierResults: boolean;
  disabled: boolean;
  editConditions: SubmitEdit;
}) {
  const m = useMessages();
  const text = turnText(source, earlier, m, view);
  return (
    <>
      {source.expandedResults && (
        <p className="transcript-action">{expansionLabel(source, m)}</p>
      )}
      <TurnLabel {...{ source, current, view, headingControls }} />
      {showHelpNote && <HelpNote />}
      {text && <p className="message-text">{text}</p>}
      {restore && earlier && (
        <RestoreSearch
          source={earlier}
          disabled={disabled}
          onEdit={editConditions}
        />
      )}
      {controls}
      {source.stopped && (
        <p className="transcript-action">{m.stoppedWaiting}</p>
      )}
      {inDistress(source.result) ? (
        <HelpLines />
      ) : (
        source.result && (
          <TurnNotice
            result={source.result}
            hasEarlierResults={hasEarlierResults}
          />
        )
      )}
    </>
  );
}

type TranscriptProps = Actions & {
  literal?: boolean;
  operatorEmail?: string;
  turns: ReturnType<typeof selectTurns>;
  setOpenResults: Dispatch<SetStateAction<Set<string>>>;
  versions: number[];
  countVersion: number | undefined;
  progress: ReactNode;
  phase: string;
  helpReply?: SearchMessage;
  announceHelp: boolean;
  conditionNotice?: ReactNode;
  editConditions: SubmitEdit;
  editCurrent: SubmitEdit;
  retryOverview: (id: string) => void;
  canExportSnapshot: (snapshot: ResultExportSnapshot) => boolean;
  expiring: ExpiryWarning | undefined;
};

export function Transcript({
  literal,
  operatorEmail,
  turns,
  setOpenResults,
  versions,
  countVersion,
  progress,
  phase,
  helpReply,
  announceHelp,
  conditionNotice,
  editConditions,
  editCurrent,
  retryOverview,
  canExportSnapshot,
  expiring,
  disabled,
  fillQuery,
  searchInstead,
  searchAnyway,
}: TranscriptProps) {
  const m = useMessages();
  const { messages, latest, latestResult, conditionTurn, results } = turns;
  const undo = undoTarget(turns, versions);
  const goesBack = (source: SearchMessage) =>
    source !== latestResult && versions.includes(source.searchVersion ?? 0);

  const hasResult = !!latestResult;
  useEffect(() => {
    if (hasResult) loadLaterParts();
  }, [hasResult]);

  function toggleResults(id: string, open: boolean) {
    setOpenResults((openIds) => {
      const next = new Set(openIds);
      if (open) next.add(id);
      else next.delete(id);
      return next;
    });
  }
  function currentResults(source: SearchMessage, view: ResultView) {
    const tools = conditionTurn?.conditionEditor;
    const state = conditionTurn?.result?.state;
    const question = view.editQuestion;

    return (
      <Results
        operatorEmail={operatorEmail}
        view={view}
        report={source.reportInteraction}
        exportSnapshot={source.exportSnapshot ?? null}
        canExportSnapshot={canExportSnapshot}
        expiring={expiring}
        anchor={source.id}
        overview={source.overview}
        disabled={disabled}
        canRestore={messages.some(goesBack)}
        undo={undo && { source: undo, disabled, onEdit: editConditions }}
        onRelax={
          question
            ? (edited) => {
                fillQuery(
                  edited ?? question,
                  source.editedFilters || !!edited,
                  edited && view.sections.missingPhrase,
                );
              }
            : undefined
        }
        onRetryOverview={() => {
          retryOverview(source.id);
        }}
        conditionEditor={
          tools && state
            ? {
                state,
                tools,
                removedBox: conditionTurn.removedBox,
                disabled,
                notice: conditionNotice,
                onEdit: editCurrent,
                canChoosePlace: view.canChoosePlace,
              }
            : undefined
        }
      />
    );
  }

  function countAction(source: SearchMessage) {
    const version = source.result?.count_version;
    // The server keeps a count until it has answered the next question.
    if (!version || version !== countVersion) return null;
    return (
      <button
        type="button"
        className="show-more-results"
        disabled={disabled}
        onClick={() =>
          void editConditions({ op: "restore", version }, (t) => t.openCount)
        }
      >
        {m.openCountButton}
      </button>
    );
  }

  function resultsFor(source: SearchMessage) {
    const view = results.get(source.id);
    if (view?.current) return currentResults(source, view);
    if (source.result?.catalog_count) return countAction(source);
    if (!view && !source.savedSearch) return <AnswerFeedback />;
    const available = goesBack(source);
    if (!available && view?.replaced) return <AnswerFeedback />;
    return previousResults(source, available, view);
  }

  function previousResults(
    source: SearchMessage,
    available: boolean,
    view?: ResultView,
  ) {
    return (
      <EarlierResults
        source={source}
        count={view?.sections.shortCount}
        available={available}
        disabled={disabled}
        onEdit={editConditions}
        onToggle={(open) => {
          toggleResults(source.id, open);
        }}
      >
        {view && !view.replaced && (
          <Results
            operatorEmail={operatorEmail}
            view={view}
            report={source.reportInteraction}
            anchor={source.id}
            overview={source.overview}
          />
        )}
      </EarlierResults>
    );
  }

  function earlierSearch(source: SearchMessage) {
    const version = source.result?.earlier_search_version;
    if (!version) return undefined;
    return messages.find((item) => item.searchVersion === version);
  }

  /** A reply has its controls beside the heading, a question below its text. */
  function controls(source: SearchMessage) {
    const copy = copyControls(source, turns, helpReply, literal);
    if (source.role === "assistant") return { headingControls: copy };
    if (source !== turns.latestQuestion) return { controls: copy };
    const edit = (
      <div className="question-actions">
        {copy}
        <EditQuestion
          question={source.text}
          disabled={disabled}
          fillQuery={fillQuery}
        />
      </div>
    );
    return { controls: edit };
  }

  function turn(source: SearchMessage, position: number) {
    const previous = position > 0 ? messages[position - 1] : undefined;
    const current = source === latest;
    const earlier = earlierSearch(source);
    const hasEarlierResults = messages
      .slice(0, position)
      .some(({ result }) => result?.search);
    const needsInput = source.result?.status === "clarification_required";
    const extra = needsInput ? " state-notice clarification" : "";
    const view = results.get(source.id);
    return (
      <Fragment key={source.id}>
        <div
          data-message-id={source.id}
          className={`message ${source.role}${extra}`}
        >
          <TurnBody
            source={source}
            view={view}
            current={current}
            {...controls(source)}
            earlier={earlier}
            restore={!!earlier && goesBack(earlier)}
            showHelpNote={source === helpReply}
            hasEarlierResults={hasEarlierResults}
            disabled={disabled}
            editConditions={editConditions}
          />
          {current && previous && (
            <ReplyActions
              source={source}
              previous={previous}
              disabled={disabled}
              fillQuery={fillQuery}
              searchInstead={searchInstead}
              searchAnyway={searchAnyway}
            />
          )}
          <FeedbackProvider report={source.reportInteraction}>
            {resultsFor(source)}
          </FeedbackProvider>
        </div>
        {current && source.role === "user" && progress}
      </Fragment>
    );
  }

  const text = progress ? "" : announce(turns, m);
  const announcement = announceHelp ? `${m.helpNote} ${text}` : text;
  return (
    <>
      <p
        className="sr-only turn-announcement"
        aria-live="polite"
        aria-atomic="true"
      >
        {phase || announcement}
      </p>
      <div
        className={
          progress && latest?.role !== "assistant"
            ? "transcript awaiting-answer"
            : "transcript"
        }
        role="group"
        aria-label={m.conversationRegion}
      >
        {!latestResult && <ExpiryNotice expiring={expiring} />}
        {messages.map(turn)}
        {latest?.role !== "user" && progress}
      </div>
    </>
  );
}
