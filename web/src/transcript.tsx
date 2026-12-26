import type { ReactNode } from "react";
import { Fragment, useEffect, useLayoutEffect, useRef, useState } from "react";

import { inDistress } from "./api/turn";
import type { SubmitEdit } from "./condition-editor";
import { CopyLink } from "./copy-link";
import { bringsHelp, HelpLines, HelpNote, helpText } from "./crisis-lines";
import {
  describeSearch,
  EarlierResults,
  RestoreSearch,
} from "./earlier-results";
import { localize, useMessages } from "./locale";
import type { Messages } from "./locale-zh-tw";
import { loadLaterParts } from "./preload";
import { conditionChanges } from "./result-conditions";
import { TurnNotice } from "./result-notices";
import { DEFAULT_RESULT_LIMIT } from "./search/attempt";
import type { ResultExportSnapshot } from "./search/export";
import type { SearchMessage } from "./search/messages";
import { hasNoticeCode, renderNotice } from "./search/notices";
import type { ResultSections, selectTurns } from "./search/summary";
import { mapCounts } from "./search/summary";
import { AnswerFeedback, FeedbackProvider } from "./search-feedback";
import { Results } from "./search-results";

function canCopy(source: SearchMessage, reply?: SearchMessage) {
  return source.role === "user" && !bringsHelp(source, reply);
}

function shortQuery(text: string): string {
  const characters = Array.from(text);
  return characters.length > 24 ? `${characters.slice(0, 24).join("")}…` : text;
}

function topicOf(message?: SearchMessage) {
  return (message?.savedSearch ?? message?.result)?.state.topic;
}

function turnText(
  source: SearchMessage,
  earlier: SearchMessage | undefined,
  m: ReturnType<typeof useMessages>,
  sections?: ResultSections,
) {
  const topic = topicOf(earlier);
  if (topic) return m.earlierSearchQuestion(topic);
  if (sections) return sections.emptyMessage;
  if (source.result) return renderNotice(source.result.message, m.notices);
  return localize(source.localizedText ?? source.text, m);
}

function TurnHeading({
  source,
  current,
}: {
  source: SearchMessage;
  current: boolean;
}) {
  const m = useMessages();
  const state = (source.savedSearch ?? source.result)?.state;
  const detail = state ? describeSearch(state, m.listSeparator) : "";
  const heading = useRef<HTMLHeadingElement>(null);
  // Scroll to the answer before the browser paints it, so that nothing jumps.
  useLayoutEffect(() => {
    if (current && document.activeElement === document.body)
      heading.current?.focus();
  }, [current]);
  return (
    <h2 className="message-label turn-heading" tabIndex={-1} ref={heading}>
      {headingLabel(source, m)}
      {detail && <span className="sr-only">{m.headingDetail(detail)}</span>}
    </h2>
  );
}

function announcementFor(
  latest: SearchMessage,
  m: Messages,
  sections?: ResultSections,
) {
  const result = latest.result;
  if (result?.search && sections) {
    const count = sections.emptyMessage
      ? m.turnComplete(sections.emptyMessage)
      : m.turnFound(sections.countLabel);
    return [count, mapCounts(result.search, sections)]
      .filter(Boolean)
      .join(" ");
  }
  if (result?.status === "clarification_required")
    return m.turnConditionsUnapplied(renderNotice(result.message, m.notices));
  if (inDistress(result)) return helpText(m);
  return result?.quotes ? m.turnQuotes(result.quotes.length) : m.turnNewReply;
}

function announce({ latest, sections }: TranscriptProps["turns"], m: Messages) {
  if (latest?.role !== "assistant") return "";
  const text = announcementFor(latest, m, sections.get(latest.id));
  // The new list can have the same number of strong matches.
  if (latest.expandedResults)
    return `${m.sentenceEnd(m.moreResultsLoaded)} ${text}`;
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

function canLoadMore(source: SearchMessage, conditionTurn?: SearchMessage) {
  const search = source.result?.search;
  return (
    source === conditionTurn &&
    source.result?.status === "ok" &&
    source.requestedTopK === DEFAULT_RESULT_LIMIT &&
    search?.cards.length === DEFAULT_RESULT_LIMIT &&
    (search.relevant_count === null ||
      search.relevant_count >= search.cards.length)
  );
}

type Actions = {
  disabled: boolean;
  fillQuery: (text: string) => void;
  searchInstead: (text: string) => Promise<false | undefined>;
  searchAnyway: (text: string, token: string) => Promise<false | undefined>;
};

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
            <button
              type="button"
              className="primary-action"
              disabled={disabled}
              onClick={() => {
                fillQuery(previous.text);
              }}
            >
              {m.editQuestion}
            </button>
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
}: {
  source: SearchMessage;
  current: boolean;
}) {
  const m = useMessages();
  if (source.role === "assistant")
    return <TurnHeading current={current} source={source} />;
  return source.text ? (
    <div className="message-label">{m.yourSearch}</div>
  ) : null;
}

function TurnBody({
  source,
  sections,
  current,
  earlier,
  restore,
  copyLink,
  showHelpNote,
  hasEarlierResults,
  disabled,
  editConditions,
}: {
  source: SearchMessage;
  sections?: ResultSections;
  current: boolean;
  earlier?: SearchMessage;
  restore: boolean;
  copyLink: boolean;
  showHelpNote: boolean;
  hasEarlierResults: boolean;
  disabled: boolean;
  editConditions: SubmitEdit;
}) {
  const m = useMessages();
  const text = turnText(source, earlier, m, sections);
  return (
    <>
      {source.expandedResults && (
        <p className="transcript-action">{m.moreResultsLoaded}</p>
      )}
      <TurnLabel source={source} current={current} />
      {showHelpNote && <HelpNote />}
      {text && <p className="message-text">{text}</p>}
      {restore && earlier && (
        <RestoreSearch
          source={earlier}
          disabled={disabled}
          onEdit={editConditions}
        />
      )}
      {copyLink && <CopyLink question={source.text} />}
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
  turns: ReturnType<typeof selectTurns>;
  versions: number[];
  progress: ReactNode;
  phase: string;
  helpReply?: SearchMessage;
  announceHelp: boolean;
  conditionNotice?: ReactNode;
  editConditions: SubmitEdit;
  editCurrent: SubmitEdit;
  retryOverview: (id: string) => void;
  canExportSnapshot: (snapshot: ResultExportSnapshot) => boolean;
};

export function Transcript({
  turns,
  versions,
  progress,
  phase,
  helpReply,
  announceHelp,
  conditionNotice,
  editConditions,
  editCurrent,
  retryOverview,
  canExportSnapshot,
  disabled,
  fillQuery,
  searchInstead,
  searchAnyway,
}: TranscriptProps) {
  const m = useMessages();
  const [openResults, setOpenResults] = useState<Set<string>>(() => new Set());
  const { messages, latest, latestResult, conditionTurn, sections, replaced } =
    turns;
  const latestOverview = turns.visibleOverview(openResults);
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
  function currentResults(source: SearchMessage) {
    const result = source.result;
    if (!result) return null;
    const tools = conditionTurn?.conditionEditor;
    const state = conditionTurn?.result?.state;
    return (
      <Results
        sections={sections.get(source.id)}
        result={result}
        report={source.reportInteraction}
        canCompare
        exportSnapshot={source.exportSnapshot ?? null}
        canExportSnapshot={canExportSnapshot}
        anchor={source.id}
        overview={source.overview}
        announceOverview={source === latest}
        showOverviewNote={source === latestOverview}
        disabled={disabled}
        canRestore={messages.some(goesBack)}
        onRelax={() => {
          fillQuery(result.state.topic);
        }}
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
                canChoosePlace: source === conditionTurn,
              }
            : undefined
        }
        isSettled={source === latest && result.status === "ok"}
        showMore={canLoadMore(source, conditionTurn)}
      />
    );
  }

  function resultsFor(source: SearchMessage) {
    if (source === latestResult) return currentResults(source);
    if (!source.result?.search && !source.savedSearch)
      return <AnswerFeedback />;
    const available = goesBack(source);
    const expanded = replaced.has(source.id);
    if (!available && expanded) return <AnswerFeedback />;
    return previousResults(source, available, expanded);
  }

  function previousResults(
    source: SearchMessage,
    available: boolean,
    expanded: boolean,
  ) {
    return (
      <EarlierResults
        source={source}
        count={sections.get(source.id)?.countLabel}
        available={available}
        disabled={disabled}
        onEdit={editConditions}
        onToggle={(open) => {
          toggleResults(source.id, open);
        }}
      >
        {source.result && !expanded && (
          <Results
            sections={sections.get(source.id)}
            result={source.result}
            report={source.reportInteraction}
            anchor={source.id}
            overview={source.overview}
            showOverviewNote={source === latestOverview}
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

  function turn(source: SearchMessage, position: number) {
    const previous = position > 0 ? messages[position - 1] : undefined;
    const current = source === latest;
    const earlier = earlierSearch(source);
    const hasEarlierResults = messages
      .slice(0, position)
      .some(({ result }) => result?.search);
    const needsInput = source.result?.status === "clarification_required";
    const extra = needsInput ? " state-notice clarification" : "";
    const copyLink = position === 0 && canCopy(source, messages[1]);
    return (
      <Fragment key={source.id}>
        <div
          data-message-id={source.id}
          className={`message ${source.role}${extra}`}
        >
          <TurnBody
            source={source}
            sections={sections.get(source.id)}
            current={current}
            copyLink={copyLink}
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
        {messages.map(turn)}
        {latest?.role !== "user" && progress}
      </div>
    </>
  );
}
