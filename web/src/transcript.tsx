import type { Dispatch, ReactNode, SetStateAction } from "react";
import { Fragment, useEffect, useLayoutEffect, useRef } from "react";

import { inDistress } from "./api/decode-replies";
import type { TurnResult } from "./api/endpoints";
import { withReference } from "./api/errors";
import type { SubmitEdit } from "./condition-editor";
import { HelpLines, HelpNote, helpText, searchHasHelp } from "./crisis-lines";
import { ExpiryNotice } from "./download-share";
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
import {
  type SearchMessage,
  searchOfVersion,
  searchState,
} from "./search/messages";
import {
  countAnswer,
  countParts,
  hasNoticeCode,
  renderNotice,
} from "./search/notices";
import { mapCounts, type ResultSections } from "./search/result-sections";
import { searchLink } from "./search/search-link";
import type { ResultView, selectTurns } from "./search/turn-views";
import { undoTarget } from "./search/turn-views";
import { SearchButton } from "./search-button";
import { AnswerFeedback, FeedbackProvider } from "./search-feedback";
import { CountAnswer, Results } from "./search-results";
import { SiteAnswer, type SitePages } from "./site-answer";

/** The link to a search. A search about somebody in distress has none. */
function linkOf(
  source: SearchMessage,
  { latest }: TranscriptProps["turns"],
  helpReply?: SearchMessage,
  literal?: boolean,
) {
  const needsHelp =
    helpReply || inDistress(latest?.result) || searchHasHelp(source);
  if (needsHelp || !source.result) return undefined;
  return searchLink(source, source.result, literal);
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
  const topic = searchState(earlier)?.topic;
  if (topic) return m.earlierSearchQuestion(topic);
  if (view) {
    const { checkFailed, emptyMessage } = view.sections;
    return checkFailed ? forOperator(emptyMessage, source, m) : emptyMessage;
  }
  if (!source.result) return localize(source.localizedText ?? source.text, m);
  const text = renderNotice(source.result.message, m.notices);
  return source.result.status === "ok" ? text : forOperator(text, source, m);
}

/** Ways between the lists for the keyboard. They show while they have focus. */
function ResultNavigation({ view }: { view: ResultView }) {
  const m = useMessages();
  return (
    <>
      {view.summaryLink && (
        <a className="pill jump-link" href={view.summaryLink}>
          {m.goToOverview}
        </a>
      )}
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
}: {
  source: SearchMessage;
  current: boolean;
  view?: ResultView;
}) {
  const m = useMessages();
  const state = searchState(source);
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
    <>
      <h2 className="turn-heading sr-only" tabIndex={-1} ref={heading}>
        {headingLabel(source, m)}
        {detail && m.headingDetail(detail)}
      </h2>
      {view && <ResultNavigation view={view} />}
    </>
  );
}

function searchAnnouncement(
  result: ResultView["result"],
  m: Messages,
  sections: ResultSections,
) {
  const { emptyMessage, farLabel, countLabel } = sections;
  const text = farLabel || emptyMessage;
  const note = result.followup_notice;
  // A counted list says no second number.
  const label = countAnswer(result, m.notices) ? "" : countLabel;
  const found = text || (label && m.sentenceEnd(label));
  const done = text ? m.turnComplete(text) : m.turnFound(countLabel);
  const count = note
    ? `${renderNotice(note, m.notices)} ${found}`.trim()
    : done;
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
  /** No change of the filters can be sent now. */
  disabled: boolean;
  /** A question is on its way, so no other one can take its place. */
  editLocked: boolean;
  fillQuery: (text: string, exact?: boolean, phrase?: string) => void;
  searchInstead: (text: string) => Promise<boolean>;
  searchAnyway: (text: string, token: string) => Promise<boolean>;
};

function EditQuestion({
  question,
  editLocked,
  fillQuery,
}: Pick<Actions, "editLocked" | "fillQuery"> & { question: string }) {
  const m = useMessages();
  return (
    <SearchButton
      className="pill"
      aria-label={m.editThisQuestion}
      disabled={editLocked}
      onClick={() => {
        fillQuery(question);
      }}
    >
      {m.edit}
    </SearchButton>
  );
}

/** Whether other words could help. A question about the site needs none. */
const isOffTopic = ({ status, message, about_site }: TurnResult) =>
  status === "rejected" && hasNoticeCode(message, "off_topic") && !about_site;

function ReplyActions({
  source,
  previous,
  disabled,
  editLocked,
  fillQuery,
  searchInstead,
  searchAnyway,
}: Actions & { source: SearchMessage; previous: SearchMessage }) {
  const m = useMessages();
  const result = source.result;
  if (!result || previous.role !== "user") return null;
  const override = result.search_anyway;
  const offTopic = isOffTopic(result);
  return (
    <>
      {result.answer && (
        <div className="notice-actions">
          <SearchButton
            className="pill"
            disabled={disabled}
            onClick={() => void searchInstead(previous.text)}
          >
            {m.searchInstead}
          </SearchButton>
        </div>
      )}
      {(offTopic || override) && (
        <div className="notice-actions">
          {offTopic && (
            <SearchButton
              className="primary-action"
              disabled={editLocked}
              onClick={() => {
                fillQuery(previous.text);
              }}
            >
              {m.editQuestion}
            </SearchButton>
          )}
          {override && (
            <SearchButton
              className="pill"
              disabled={disabled}
              onClick={() => void searchAnyway(previous.text, override)}
            >
              {inDistress(result)
                ? m.lookingForDatasets
                : m.searchAnyway(shortQuery(previous.text))}
            </SearchButton>
          )}
        </div>
      )}
    </>
  );
}

function MessageText({
  text,
  source: { role, result },
  sitePages,
  children,
}: {
  text: string;
  source: SearchMessage;
  sitePages: SitePages;
  children: ReactNode;
}) {
  const m = useMessages();
  if (!text) return null;
  if (result?.about_site)
    return (
      <SiteAnswer about={result.about_site} otherwise={text} {...sitePages} />
    );
  const count = result?.catalog_count && countParts(text);
  if (count)
    return (
      <div className="result-note">
        <CountAnswer {...count} />
      </div>
    );
  if (role !== "user") return <p className="message-text">{text}</p>;
  return (
    <div className="question-line">
      <span className="sr-only">{m.yourSearch}</span>
      <p className="message-text">{text}</p>
      {children}
    </div>
  );
}

/** An earlier count says its number above its list. */
const shortCount = (view: ResultView | undefined, m: Messages) =>
  view && !countAnswer(view.result, m.notices)
    ? view.sections.countLabel
    : undefined;

/** Whether the heading of the list says the answer to "how many". */
const isInHeading = (view: ResultView | undefined, m: Messages) =>
  !!view?.current && !!countAnswer(view.result, m.notices);

function TurnBody({
  source,
  view,
  current,
  earlier,
  restore,
  editButton,
  showHelpNote,
  hasEarlierResults,
  disabled,
  editConditions,
  sitePages,
}: {
  source: SearchMessage;
  view?: ResultView;
  current: boolean;
  earlier?: SearchMessage;
  restore: boolean;
  editButton: ReactNode;
  showHelpNote: boolean;
  hasEarlierResults: boolean;
  disabled: boolean;
  editConditions: SubmitEdit;
  sitePages: SitePages;
}) {
  const m = useMessages();
  const text = turnText(source, earlier, m, view);
  return (
    <>
      {source.expandedResults && (
        <p className="transcript-action">{expansionLabel(source, m)}</p>
      )}
      {source.role === "assistant" && (
        <TurnHeading {...{ source, current, view }} />
      )}
      {showHelpNote && <HelpNote />}
      <MessageText text={text} source={source} sitePages={sitePages}>
        {editButton}
      </MessageText>
      {restore && earlier && (
        <RestoreSearch
          source={earlier}
          disabled={disabled}
          onEdit={editConditions}
        />
      )}
      {/* The notice says it for the newest question. */}
      {source.stopped && !current && (
        <p className="transcript-action">{m.stoppedWaiting}</p>
      )}
      {inDistress(source.result) ? (
        <HelpLines />
      ) : (
        source.result && (
          <TurnNotice
            result={source.result}
            hasEarlierResults={hasEarlierResults}
            inHeading={isInHeading(view, m)}
          />
        )
      )}
    </>
  );
}

type TranscriptProps = Actions & {
  /** The seconds until the site takes a changed filter again. */
  filterWait: number;
  literal?: boolean;
  operatorEmail?: string;
  sitePages: SitePages;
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
  sitePages,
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
  filterWait,
  editLocked,
  fillQuery,
  searchInstead,
  searchAnyway,
}: TranscriptProps) {
  const m = useMessages();
  const { messages, latest, latestResult, latestReply, results } = turns;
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
    const tools = latestReply?.conditionEditor;
    const state = latestReply?.result?.state;

    return (
      <Results
        operatorEmail={operatorEmail}
        view={view}
        link={linkOf(source, turns, helpReply, literal)}
        report={source.reportInteraction}
        exportSnapshot={source.exportSnapshot ?? null}
        canExportSnapshot={canExportSnapshot}
        expiring={expiring}
        anchor={source.id}
        overview={source.overview}
        disabled={disabled}
        canRestore={messages.some(goesBack)}
        undo={undo && { source: undo, disabled, onEdit: editConditions }}
        editLocked={editLocked}
        onReword={(question, isUnquoted) => {
          const phrase = isUnquoted ? view.sections.missingPhrase : undefined;
          fillQuery(question, true, phrase);
        }}
        onRetryOverview={() => {
          retryOverview(source.id);
        }}
        conditionEditor={
          tools && state
            ? {
                state,
                tools,
                removedBox: latestReply.removedBox,
                disabled,
                filterWait,
                notice: conditionNotice,
                onEdit: editCurrent,
              }
            : undefined
        }
      />
    );
  }

  // A count brings its datasets along. Where the list failed, the page asks
  // for it.
  function countAction(source: SearchMessage) {
    const version = source.result?.count_version;
    // The server keeps a count until it has answered the next question.
    if (!version || version !== countVersion) return null;
    return (
      <SearchButton
        className="pill"
        disabled={disabled}
        onClick={() =>
          void editConditions({ op: "restore", version }, (t) => t.openCount)
        }
      >
        {m.openCount}
      </SearchButton>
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

  /** After a reload, the topic and the filters are all that a search shows. */
  function savedLine({ savedSearch }: SearchMessage) {
    return savedSearch && describeSearch(savedSearch.state);
  }

  function previousResults(
    source: SearchMessage,
    available: boolean,
    view?: ResultView,
  ) {
    const line = savedLine(source);
    return (
      <EarlierResults
        source={source}
        isRepeated={messages.some(
          (other) => other !== source && line && savedLine(other) === line,
        )}
        count={shortCount(view, m)}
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
    return version ? searchOfVersion(messages, version) : undefined;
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
            editButton={
              source === turns.latestQuestion && (
                <EditQuestion
                  question={source.text}
                  {...{ editLocked, fillQuery }}
                />
              )
            }
            earlier={earlier}
            restore={!!earlier && goesBack(earlier)}
            showHelpNote={source === helpReply}
            hasEarlierResults={hasEarlierResults}
            disabled={disabled}
            editConditions={editConditions}
            sitePages={sitePages}
          />
          {current && previous && (
            <ReplyActions
              source={source}
              previous={previous}
              disabled={disabled}
              editLocked={editLocked}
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
