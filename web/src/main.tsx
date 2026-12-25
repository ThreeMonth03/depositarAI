import type { RefObject } from "react";
import {
  Fragment,
  lazy,
  Suspense,
  useEffect,
  useImperativeHandle,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import { createRoot } from "react-dom/client";
import TextareaAutosize from "react-textarea-autosize";

import { AgentChoice, useAgentTitle } from "./agents";
import { inDistress } from "./api/turn";
import { CopyLink } from "./copy-link";
import {
  bringsHelp,
  HelpLines,
  HelpNote,
  helpPlace,
  helpText,
} from "./crisis-lines";
import { EarlierResults, RestoreSearch } from "./earlier-results";
import { localize, useMessages } from "./locale";
import { loadLaterParts } from "./preload";
import { conditionChanges } from "./result-conditions";
import { TurnNotice } from "./result-notices";
import { DEFAULT_RESULT_LIMIT } from "./search/attempt";
import { takeLinkedQuestion } from "./search/link";
import type { SearchMessage } from "./search/messages";
import { hasNoticeCode, renderNotice } from "./search/notices";
import {
  MAX_QUERY_LENGTH,
  queryTooLong,
  useSearchSession,
} from "./search/session";
import { resultCount, resultSummary } from "./search/summary";
import { SearchAccess, SiteNoticeBanner } from "./search-access";
import { AnswerFeedback, FeedbackProvider } from "./search-feedback";
import {
  followMovedChapter,
  SearchHelp,
  useHelpNavigation,
} from "./search-help";
import { RetryCountdown, SearchProgress } from "./search-progress";
import { Results } from "./search-results";
import { BrandMark, SiteFooter, SiteHeader, siteHref } from "./site-chrome";
import { TraceChoice } from "./trace-choice";

import "./styles.css";

const PrivacyPage = lazy(() => import("./privacy/page"));

type Composer = {
  focus: () => void;
  setText: (text: string) => void;
  getText: () => string;
};

function SearchComposer({
  control,
  disabled,
  placeholder,
  onSubmit,
}: {
  control: RefObject<Composer | null>;
  disabled: boolean;
  placeholder: string;
  onSubmit: (text: string) => void;
}) {
  const m = useMessages();
  const input = useRef<HTMLTextAreaElement>(null);
  const [text, setText] = useState("");
  useImperativeHandle(control, () => ({
    focus: () => input.current?.focus(),
    setText,
    getText: () => input.current?.value ?? "",
  }));
  const tooLong = queryTooLong(text);
  const query = text.trim();
  const canSubmit = !disabled && !tooLong && !!query;
  return (
    <>
      {tooLong && (
        <div
          id="query-length-error"
          className="state-notice error"
          role="alert"
        >
          <p>{m.queryLength(MAX_QUERY_LENGTH)}</p>
        </div>
      )}
      <form
        className="composer"
        role="search"
        aria-label={m.composerRegion}
        onMouseDown={(event) => {
          if (event.button === 0 && event.target === event.currentTarget) {
            event.preventDefault();
            input.current?.focus();
          }
        }}
        onSubmit={(event) => {
          event.preventDefault();
          if (!canSubmit) return;
          setText("");
          onSubmit(query);
        }}
      >
        <TextareaAutosize
          ref={input}
          name="input"
          value={text}
          onChange={(event) => setText(event.currentTarget.value)}
          onKeyDown={(event) => {
            if (
              event.key === "Enter" &&
              !event.shiftKey &&
              !event.nativeEvent.isComposing &&
              event.keyCode !== 229
            ) {
              event.preventDefault();
              event.currentTarget.form?.requestSubmit();
            }
          }}
          aria-label={m.composerInput}
          aria-invalid={tooLong || undefined}
          aria-describedby={tooLong ? "query-length-error" : undefined}
          placeholder={placeholder}
          disabled={disabled}
        />
        <button
          type="submit"
          disabled={!canSubmit}
          aria-label={m.composerSubmit}
        >
          <span aria-hidden="true">↑</span>
        </button>
      </form>
    </>
  );
}

function shortQuery(text: string): string {
  const characters = [...text];
  return characters.length > 24 ? `${characters.slice(0, 24).join("")}…` : text;
}

function topicOf(message?: SearchMessage) {
  return (message?.savedSearch ?? message?.result)?.state.topic;
}

function turnText(
  source: SearchMessage,
  earlier: SearchMessage | undefined,
  m: ReturnType<typeof useMessages>,
) {
  const topic = topicOf(earlier);
  if (topic) return m.earlierSearchQuestion(topic);
  if (source.result?.search) return resultSummary(source.result.search);
  if (source.result) return renderNotice(source.result.message, m.notices);
  return localize(source.localizedText ?? source.text, m);
}

function TurnHeading({ label, current }: { label: string; current: boolean }) {
  const heading = useRef<HTMLHeadingElement>(null);
  // Scroll to the answer before the browser paints it, so that nothing jumps.
  useLayoutEffect(() => {
    if (current && document.activeElement === document.body)
      heading.current?.focus();
  }, [current]);
  return (
    <h2 className="message-label turn-heading" tabIndex={-1} ref={heading}>
      {label}
    </h2>
  );
}

function SearchApp() {
  const m = useMessages();
  const examples = m.searchExamples;
  const titleOf = useAgentTitle();
  const { showHelp, helpPath, helpLink, openHelp, returnToSearch } =
    useHelpNavigation();
  const [openResults, setOpenResults] = useState<Set<string>>(() => new Set());
  const composer = useRef<Composer>(null);
  const {
    messages,
    versions,
    canExportSnapshot,
    isRunning,
    stopWaiting,
    canRestartStoppedTurn,
    waiting,
    isResetting,
    trace,
    hasSession,
    withdrawTrace,
    notice,
    mustReset,
    clock,
    epoch,
    access,
    draft,
    canRetry,
    retryText,
    retryAt,
    retry,
    reset,
    submit,
    searchAnyway,
    searchInstead,
    agent,
    setAgent,
    editConditions,
    retryOverview,
  } = useSearchSession(showHelp, () => composer.current?.getText() ?? "");

  const { info: accessInfo, verification } = access;
  const turnPending = useRef(false);
  const retryTurn = useRef<HTMLButtonElement>(null);
  const restoreConditions = useRef(false);
  const stoppedFocus = useRef(false);
  const restartStopped = useRef<HTMLButtonElement>(null);
  const restartFocus = useRef(false);

  useEffect(() => {
    if (!restartFocus.current) return;
    restartFocus.current = false;
    composer.current?.focus();
  }, [epoch]);

  useEffect(() => {
    if (draft === null) return;
    const control = composer.current;
    // Text that comes back never replaces what the visitor typed meanwhile.
    if (draft && control?.getText()) return;
    control?.setText(draft);
  }, [draft, epoch]);

  useEffect(() => {
    const fillFromLink = () => {
      const question = takeLinkedQuestion(MAX_QUERY_LENGTH);
      if (question) composer.current?.setText(question);
    };
    fillFromLink();
    // A link that is opened in this tab only changes the address.
    window.addEventListener("hashchange", fillFromLink);
    return () => window.removeEventListener("hashchange", fillFromLink);
  }, []);

  const newestFirst = [...messages].reverse();
  const latestResultId = newestFirst.find(
    (message) => message.result?.search,
  )?.id;
  const goesBack = ({ id, searchVersion = 0 }: SearchMessage) =>
    id !== latestResultId && versions.includes(searchVersion);
  const latestOverviewId = newestFirst.find(
    (message) =>
      message.overview?.state === "ready" &&
      (message.id === latestResultId || openResults.has(message.id)),
  )?.id;
  const composerDisabled =
    isRunning ||
    isResetting ||
    trace.isBlocked ||
    mustReset ||
    verification?.phase === "leaving" ||
    access.status !== "ready";
  const hasConversation = messages.length > 0;
  const resetButton = (
    <button
      className="reset"
      onClick={() => {
        restartFocus.current = true;
        setAgent(undefined);
        void reset();
      }}
      disabled={isRunning || trace.isWithdrawing || isResetting}
    >
      {m.newSearch}
    </button>
  );
  const latest = messages[messages.length - 1];
  const conditionTurn = newestFirst.find(
    (message) => message.role === "assistant",
  );
  function toggleResults(id: string, open: boolean) {
    setOpenResults((openIds) => {
      const next = new Set(openIds);
      if (open) next.add(id);
      else next.delete(id);
      return next;
    });
  }
  function fillQuery(query: string) {
    composer.current?.setText(query);
    composer.current?.focus();
  }

  useEffect(() => {
    if (isRunning) {
      turnPending.current = true;
      return;
    }
    if (!turnPending.current) return;
    turnPending.current = false;
    const fallback = restoreConditions.current
      ? document.querySelector<HTMLElement>(".condition-tools")
      : composer.current;
    restoreConditions.current = false;
    // A completed reply moves focus when its heading is rendered.
    if (
      !showHelp &&
      latest?.role !== "assistant" &&
      !stoppedFocus.current &&
      document.activeElement === document.body
    ) {
      (retryTurn.current ?? restartStopped.current ?? fallback)?.focus();
    }
  }, [isRunning, latest?.role, showHelp]);

  useEffect(() => {
    if (!showHelp && !isRunning && stoppedFocus.current) {
      stoppedFocus.current = false;
      (canRestartStoppedTurn
        ? restartStopped.current
        : composer.current
      )?.focus();
    }
  }, [canRestartStoppedTurn, isRunning, showHelp]);

  const hasResult = latestResultId !== undefined;
  useEffect(() => {
    if (hasResult) loadLaterParts();
  }, [hasResult]);

  const help = helpPlace(messages);
  let announcement = "";
  if (!isRunning && latest?.role === "assistant") {
    const search = latest.result?.search;
    if (search) {
      const { label } = resultCount(
        search,
        latest.result?.comparison_visible_count,
      );
      const summary = resultSummary(search);
      announcement = summary ? m.turnComplete(summary) : m.turnFound(label);
    } else if (latest.result?.status === "clarification_required") {
      announcement = m.turnConditionsUnapplied(
        renderNotice(latest.result.message, m.notices),
      );
    } else if (inDistress(latest.result)) {
      announcement = helpText(m);
    } else {
      const quotes = latest.result?.quotes;
      announcement = quotes ? m.turnQuotes(quotes.length) : m.turnNewReply;
    }
    // "Load more" keeps the line, which was read out with the first results.
    if (latest.result && !latest.expandedResults)
      announcement =
        `${announcement} ${conditionChanges(latest.result)}`.trim();
  }
  if (!isRunning && help?.isNew && (help.reply || notice))
    announcement = `${m.helpNote} ${announcement}`;
  const showConditionAccess =
    verification?.condition && latestResultId && conditionTurn?.conditionEditor;
  const siteNotice = accessInfo?.site_notice;
  const agents = accessInfo?.agents;
  const asked = agents?.find(({ name }) => name === agent);
  const accessNotice = (
    <SearchAccess
      status={access.status}
      maintenance={localize(access.maintenance, m)}
      phase={verification?.phase}
      interrupted={verification?.interrupted ?? false}
      condition={verification?.condition ?? false}
      retryVerification={access.retryVerification}
      confirmVerification={access.confirmVerification}
      cancelVerification={access.cancelVerification}
      recheck={access.recheck}
    />
  );
  const progress = isRunning && (
    <SearchProgress
      visible={!showHelp}
      waiting={waiting}
      onStop={() => {
        stoppedFocus.current = true;
        stopWaiting(composer.current?.getText() ?? "");
      }}
    />
  );
  return (
    <>
      <div
        className={`app-shell ${hasConversation ? "has-conversation" : "home"}`}
        hidden={showHelp}
      >
        <SiteHeader>
          {access.status === "ready" && (
            <TraceChoice
              key={epoch}
              policy={accessInfo?.trace_policy}
              selected={trace.isChosen}
              setSelected={trace.setChosen}
              trace={trace.status}
              error={trace.error ? m[trace.error] : ""}
              hasSession={hasSession}
              locked={isRunning || isResetting || mustReset}
              withdrawing={trace.isWithdrawing}
              withdraw={withdrawTrace}
            />
          )}
          <a
            className="help-link"
            href={siteHref(helpPath)}
            ref={helpLink}
            onClick={openHelp}
          >
            {m.help}
          </a>
          {hasConversation && resetButton}
        </SiteHeader>
        <div className="site-notice-slot">
          {siteNotice && (
            <SiteNoticeBanner
              key={JSON.stringify(siteNotice)}
              notice={siteNotice}
              onDismiss={() => composer.current?.focus()}
            />
          )}
        </div>
        <main>
          <div className="thread" key={epoch}>
            <div className="viewport">
              {hasConversation ? (
                <h1 className="sr-only">{m.siteTitle}</h1>
              ) : (
                <div className="home-brand">
                  <h1 className="home-title" aria-labelledby="home-name">
                    <BrandMark size="large" nameId="home-name" />
                  </h1>
                  <p className="home-subtitle">{m.homeSubtitle}</p>
                </div>
              )}
              <p
                className="sr-only turn-announcement"
                aria-live="polite"
                aria-atomic="true"
              >
                {announcement}
              </p>
              <div
                className={
                  isRunning && latest?.role !== "assistant"
                    ? "transcript awaiting-answer"
                    : "transcript"
                }
                role="group"
                aria-label={m.conversationRegion}
              >
                {messages.map((source, position) => {
                  const previous = messages[position - 1];
                  const search = source.result?.search;
                  const version = source.result?.earlier_search_version;
                  const earlier = version
                    ? messages.find((item) => item.searchVersion === version)
                    : undefined;
                  const displayText = turnText(source, earlier, m);
                  const override =
                    source === latest && previous?.role === "user"
                      ? source.result?.search_anyway
                      : undefined;
                  const offTopic =
                    source === latest &&
                    source.result?.status === "rejected" &&
                    hasNoticeCode(source.result.message, "off_topic");
                  const hasEarlierResults = messages
                    .slice(0, position)
                    .some(({ result }) => result?.search);
                  const nextResult = messages
                    .slice(position + 1)
                    .find(({ result }) => result?.search);
                  const needsInput =
                    source.result?.status === "clarification_required";
                  const available = goesBack(source);
                  const count = search
                    ? resultCount(
                        search,
                        source.result?.comparison_visible_count,
                      )
                    : null;
                  return (
                    <Fragment key={source.id}>
                      <div
                        data-message-id={source.id}
                        className={`message ${source.role}${needsInput ? " state-notice clarification" : ""}`}
                      >
                        {source.expandedResults && (
                          <p className="transcript-action">
                            {m.moreResultsLoaded}
                          </p>
                        )}
                        {source.role === "assistant" ? (
                          <TurnHeading
                            current={source === latest}
                            label={
                              source.savedSearch
                                ? m.earlierSearch
                                : count
                                  ? m.turnResults
                                  : needsInput
                                    ? m.turnClarification
                                    : m.turnReply
                            }
                          />
                        ) : source.text ? (
                          <div className="message-label">{m.yourSearch}</div>
                        ) : null}
                        {source === help?.reply && <HelpNote />}
                        {displayText && (
                          <p className="message-text">{displayText}</p>
                        )}
                        {earlier && goesBack(earlier) && (
                          <RestoreSearch
                            source={earlier}
                            disabled={composerDisabled}
                            onEdit={editConditions}
                          />
                        )}
                        {position === 0 &&
                          source.role === "user" &&
                          !bringsHelp(source, messages[1]) && (
                            <CopyLink question={source.text} />
                          )}
                        {source.stopped && (
                          <p className="transcript-action">
                            {m.stoppedWaiting}
                          </p>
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
                        {source === latest && source.result?.answer && (
                          <div className="notice-actions">
                            <button
                              type="button"
                              className="search-anyway"
                              disabled={composerDisabled}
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
                                disabled={composerDisabled}
                                onClick={() => fillQuery(examples[0].query)}
                              >
                                {m.enterTopic}
                              </button>
                            )}
                            {override && (
                              <button
                                type="button"
                                className="search-anyway"
                                disabled={
                                  composerDisabled || trace.isWithdrawing
                                }
                                onClick={() =>
                                  void searchAnyway(previous.text, override)
                                }
                              >
                                {inDistress(source.result)
                                  ? m.lookingForDatasets
                                  : m.searchAnyway(shortQuery(previous.text))}
                              </button>
                            )}
                          </div>
                        )}
                        <FeedbackProvider report={source.reportInteraction}>
                          {(search || source.savedSearch) &&
                          source.id !== latestResultId &&
                          (available || !nextResult?.expandedResults) ? (
                            <EarlierResults
                              source={source}
                              count={count?.label}
                              available={available}
                              disabled={composerDisabled}
                              onEdit={editConditions}
                              onToggle={(open) => {
                                toggleResults(source.id, open);
                              }}
                            >
                              {source.result &&
                                !nextResult?.expandedResults && (
                                  <Results
                                    result={source.result}
                                    report={source.reportInteraction}
                                    anchor={source.id}
                                    overview={source.overview}
                                    showOverviewNote={
                                      source.id === latestOverviewId
                                    }
                                  />
                                )}
                            </EarlierResults>
                          ) : source.result && source.id === latestResultId ? (
                            <Results
                              result={source.result}
                              report={source.reportInteraction}
                              exportSnapshot={source.exportSnapshot ?? null}
                              canExportSnapshot={canExportSnapshot}
                              anchor={source.id}
                              overview={source.overview}
                              showOverviewNote={source.id === latestOverviewId}
                              disabled={composerDisabled}
                              canRestore={messages.some(goesBack)}
                              onRelax={() =>
                                fillQuery(source.result!.state.topic)
                              }
                              onRetryOverview={() => retryOverview(source.id)}
                              conditionEditor={
                                conditionTurn?.conditionEditor &&
                                conditionTurn.result
                                  ? {
                                      state: conditionTurn.result.state,
                                      tools: conditionTurn.conditionEditor,
                                      disabled: composerDisabled,
                                      notice: showConditionAccess
                                        ? accessNotice
                                        : undefined,
                                      onEdit: (edit, label) => {
                                        restoreConditions.current = true;
                                        return editConditions(edit, label);
                                      },
                                    }
                                  : undefined
                              }
                              isSettled={
                                source === latest &&
                                source.result.status === "ok"
                              }
                              showMore={
                                source.id === conditionTurn?.id &&
                                source.result.status === "ok" &&
                                source.requestedTopK === DEFAULT_RESULT_LIMIT &&
                                search?.cards.length === DEFAULT_RESULT_LIMIT &&
                                (search.relevant_count === null ||
                                  search.relevant_count >= search.cards.length)
                              }
                            />
                          ) : (
                            <AnswerFeedback />
                          )}
                        </FeedbackProvider>
                      </div>
                      {source === latest && source.role === "user" && progress}
                    </Fragment>
                  );
                })}
                {latest?.role !== "user" && progress}
              </div>
              {!showHelp && !showConditionAccess && accessNotice}
              {!hasConversation &&
                verification &&
                (verification.query || hasSession) && (
                  <div className="notice-actions">{resetButton}</div>
                )}
              {notice && help && !help.reply && <HelpNote />}
              {notice && (
                <div className={`state-notice ${notice.tone}`} role="alert">
                  <p>{localize(notice.message, m)}</p>
                  {retryAt !== null && (
                    <RetryCountdown key={retryAt} until={retryAt} />
                  )}
                  <div className="notice-actions">
                    {!hasConversation && mustReset && resetButton}
                    {canRestartStoppedTurn && (
                      <button
                        ref={restartStopped}
                        disabled={isResetting}
                        onClick={() => {
                          restartFocus.current = true;
                          void reset();
                        }}
                      >
                        {m.restartKeepQuestion}
                      </button>
                    )}
                    {canRetry && (
                      <button
                        ref={retryTurn}
                        onClick={() => {
                          if ((composer.current?.getText() ?? "") === retryText)
                            composer.current?.setText("");
                          void retry();
                        }}
                        disabled={
                          isRunning ||
                          isResetting ||
                          trace.isBlocked ||
                          access.status !== "ready"
                        }
                      >
                        {m.retrySearch}
                      </button>
                    )}
                  </div>
                </div>
              )}
              <div className="composer-area">
                <SearchComposer
                  control={composer}
                  disabled={composerDisabled}
                  placeholder={
                    asked
                      ? m.agentPlaceholder(titleOf(asked.title))
                      : hasConversation
                        ? m.followUpPlaceholder
                        : m.searchPlaceholder
                  }
                  onSubmit={(text) => void submit(text)}
                />
                {agents && (
                  <AgentChoice
                    agents={agents}
                    chosen={agent}
                    disabled={composerDisabled}
                    onChoose={(name) => {
                      setAgent(name);
                      composer.current?.focus();
                    }}
                  />
                )}
              </div>
              {!hasConversation && (
                <section
                  className="examples"
                  aria-label={m.searchExamplesRegion}
                >
                  {examples.map((example) => (
                    <button
                      key={example.query}
                      type="button"
                      disabled={composerDisabled}
                      aria-label={m.fillExample(example.label)}
                      onClick={() => {
                        setAgent(undefined);
                        fillQuery(example.query);
                      }}
                    >
                      {example.label}
                    </button>
                  ))}
                </section>
              )}
            </div>
          </div>
        </main>
        <SiteFooter openHelp={openHelp} hasSearch={hasConversation} />
      </div>
      {showHelp && (
        <SearchHelp
          clock={clock}
          access={accessInfo}
          hasSearch={hasConversation}
          returnToSearch={returnToSearch}
        />
      )}
    </>
  );
}

if (!followMovedChapter())
  createRoot(document.getElementById("root")!).render(
    location.pathname === "/privacy" ? (
      <Suspense fallback={null}>
        <PrivacyPage />
      </Suspense>
    ) : (
      <SearchApp />
    ),
  );
