import {
  Fragment,
  lazy,
  Suspense,
  useEffect,
  useImperativeHandle,
  useRef,
  useState,
} from "react";
import type { RefObject } from "react";
import { createRoot } from "react-dom/client";
import TextareaAutosize from "react-textarea-autosize";
import { AnswerFeedback, FeedbackProvider } from "./search-feedback";
import {
  DEFAULT_RESULT_LIMIT,
  QUERY_LENGTH_MESSAGE,
  queryTooLong,
  useSearchSession,
} from "./search/session";
import { resultCount } from "./search/summary";
import { Results, TurnNotice } from "./search-results";
import { RetryCountdown, SearchProgress } from "./search-progress";
import { SearchAccess, SiteNoticeBanner } from "./search-access";
import { BrandMark, SearchHelp, useHelpNavigation } from "./search-help";
import { TraceChoice } from "./trace-choice";
import { areaLabel } from "./map-area";
import "./styles.css";

const MapSearch = lazy(() => import("./map-search"));
const PrivacyPage = lazy(() => import("./privacy/page"));

const examples = [
  {
    label: "河川水質",
    query: "找河川水質觀測資料",
  },
  {
    label: "氣候變遷（2020～2025 年）",
    query: "找 2020 到 2025 年的氣候資料",
  },
  {
    label: "土地利用（CSV）",
    query: "找土地利用的 CSV 資料",
  },
  { label: "颱風路徑", query: "找颱風路徑資料" },
];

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
          <p>{QUERY_LENGTH_MESSAGE}</p>
        </div>
      )}
      <form
        className="composer"
        role="search"
        aria-label="資料集搜尋"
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
          aria-label="搜尋或追問"
          aria-invalid={tooLong || undefined}
          aria-describedby={tooLong ? "query-length-error" : undefined}
          placeholder={placeholder}
          disabled={disabled}
        />
        <button type="submit" disabled={!canSubmit} aria-label="送出搜尋">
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

function TurnHeading({ label, current }: { label: string; current: boolean }) {
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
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
  const {
    showHelp,
    helpPath,
    helpLink,
    openHelp,
    returnToSearch,
    focusDestination,
  } = useHelpNavigation();
  const [openResults, setOpenResults] = useState<Set<string>>(() => new Set());
  const [mapDisclosure, setMapDisclosure] = useState<{
    epoch: number;
    area?: string;
    open: boolean;
  }>();
  const {
    messages,
    canExportSnapshot,
    isRunning,
    stopWaiting,
    canRestartStoppedTurn,
    waiting,
    isResetting,
    captureChoice,
    setCaptureChoice,
    trace,
    traceError,
    isTraceBusy,
    captureBlocked,
    hasSession,
    withdrawCapture,
    notice,
    mustReset,
    clock,
    epoch,
    access,
    accessMaintenance,
    accessInfo,
    verification,
    draft,
    draftArea,
    setDraftArea,
    retryVerification,
    confirmVerification,
    cancelVerification,
    canRetry,
    maintenanceDraftText,
    retryAt,
    retry,
    reset,
    submit,
    searchAnyway,
    editConditions,
    recheckAccess,
    retryOverview,
  } = useSearchSession(showHelp);

  const composer = useRef<Composer>(null);
  const turnPending = useRef(false);
  const retryTurn = useRef<HTMLButtonElement>(null);
  const restoreConditions = useRef(false);
  const stoppedFocus = useRef(false);
  const restartStopped = useRef<HTMLButtonElement>(null);
  const restartFocus = useRef(false);
  const mapTrigger = useRef<HTMLButtonElement>(null);
  const restoreMapFocus = useRef(false);

  useEffect(() => {
    if (!restartFocus.current) return;
    restartFocus.current = false;
    composer.current?.focus();
  }, [epoch]);

  useEffect(() => {
    if (draft === null) return;
    const control = composer.current;
    if (draft === maintenanceDraftText && control?.getText()) return;
    control?.setText(draft);
  }, [draft, epoch, maintenanceDraftText]);

  const newestFirst = [...messages].reverse();
  const latestResultId = newestFirst.find(
    (message) => message.result?.search,
  )?.id;
  const latestOverviewId = newestFirst.find(
    (message) =>
      message.overview?.state === "ready" &&
      (message.id === latestResultId || openResults.has(message.id)),
  )?.id;
  const composerDisabled =
    isRunning ||
    isResetting ||
    captureBlocked ||
    mustReset ||
    verification?.phase === "leaving" ||
    access !== "ready";
  const hasConversation = messages.length > 0;
  const resetButton = (
    <button
      className="reset"
      onClick={() => {
        restartFocus.current = true;
        void reset();
      }}
      disabled={isRunning || isTraceBusy || isResetting}
    >
      ＋ 新搜尋
    </button>
  );
  const latest = messages[messages.length - 1];
  const conditionTurn = newestFirst.find(
    (message) => message.role === "assistant",
  );
  const place = conditionTurn?.result?.state.place;
  const selectedArea = draftArea ?? place;
  const mapOpen =
    mapDisclosure?.epoch === epoch && mapDisclosure.area === selectedArea
      ? mapDisclosure.open
      : !!selectedArea;
  const placeId = conditionTurn?.conditionTools?.ids.place;
  const selectedAreaLabel = areaLabel(selectedArea);

  function selectArea(area: string) {
    setDraftArea(area);
    setMapDisclosure({ epoch, area, open: true });
    composer.current?.focus();
  }

  function clearArea() {
    if (draftArea) {
      setDraftArea(undefined);
      setMapDisclosure({ epoch, area: place, open: mapOpen });
      mapTrigger.current?.focus();
    } else if (placeId) {
      restoreMapFocus.current = true;
      void editConditions({ op: "remove", id: placeId }, "清除地區");
    }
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
    const fallback = restoreMapFocus.current
      ? mapTrigger.current
      : restoreConditions.current
        ? document.querySelector<HTMLElement>(".condition-tools")
        : composer.current;
    restoreMapFocus.current = false;
    restoreConditions.current = false;
    // A completed reply moves focus when its heading is rendered.
    if (
      !showHelp &&
      latest?.role !== "assistant" &&
      !stoppedFocus.current &&
      document.activeElement === document.body
    ) {
      (retryTurn.current ?? fallback)?.focus();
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

  let announcement = "";
  if (!isRunning && latest?.role === "assistant") {
    const search = latest.result?.search;
    if (search) {
      const { count, label } = resultCount(search);
      announcement = latest.text
        ? `搜尋已完成。${latest.text}`
        : `找到 ${count} ${label}。`;
    } else if (latest.result?.status === "clarification_required") {
      announcement = `${latest.text} 新條件尚未套用。`;
    } else {
      announcement = "已有新的回覆。";
    }
  }
  const showConditionAccess =
    verification?.condition && latestResultId && conditionTurn?.conditionTools;
  const siteNotice = accessInfo?.site_notice;
  const accessNotice = (
    <SearchAccess
      status={access}
      maintenance={accessMaintenance}
      phase={verification?.phase}
      interrupted={verification?.interrupted ?? false}
      condition={verification?.condition ?? false}
      retryVerification={() =>
        retryVerification(composer.current?.getText() ?? "")
      }
      confirmVerification={confirmVerification}
      cancelVerification={cancelVerification}
      recheck={recheckAccess}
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
        {siteNotice && (
          <SiteNoticeBanner
            key={JSON.stringify(siteNotice)}
            notice={siteNotice}
            onDismiss={() => composer.current?.focus()}
          />
        )}
        <header className="site-header">
          {hasConversation && <BrandMark />}
          <div className="header-actions">
            {access === "ready" && (
              <TraceChoice
                key={epoch}
                policy={accessInfo?.trace_policy}
                selected={captureChoice}
                setSelected={setCaptureChoice}
                trace={trace}
                error={traceError}
                hasSession={hasSession}
                locked={isRunning || isResetting || mustReset}
                withdrawing={isTraceBusy}
                withdraw={withdrawCapture}
              />
            )}
            <a
              className="explore"
              href="https://data.depositar.io"
              target="_blank"
              rel="noopener noreferrer"
              aria-label="探索 depositar（另開新視窗）"
            >
              <span aria-hidden="true">
                <span className="explore-prefix">探索 </span>depositar ↗
              </span>
            </a>
            <a
              className="help-link"
              href={helpPath}
              ref={helpLink}
              onClick={openHelp}
            >
              說明
            </a>
            {hasConversation && resetButton}
          </div>
        </header>
        <main>
          <div className="thread" key={epoch}>
            <div className="viewport">
              {hasConversation ? (
                <h1 className="sr-only">depositar AI</h1>
              ) : (
                <div className="home-brand">
                  <h1 className="home-title" aria-labelledby="home-name">
                    <BrandMark size="large" nameId="home-name" />
                  </h1>
                  <p className="home-subtitle">
                    用一句話搜尋 depositar 的研究資料
                  </p>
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
                aria-label="本次搜尋對話"
              >
                {messages.map((source, position) => {
                  const previous = messages[position - 1];
                  const override =
                    source === latest && previous?.role === "user"
                      ? source.result?.search_anyway
                      : undefined;
                  const offTopic =
                    source === latest &&
                    source.result?.status === "rejected" &&
                    source.text === "請描述你想找的公開資料集。";
                  const hasEarlierResults = messages
                    .slice(0, position)
                    .some((m) => m.result?.search);
                  const nextResult = messages
                    .slice(position + 1)
                    .find((m) => m.result?.search);
                  const needsInput =
                    source.result?.status === "clarification_required";
                  const count = source.result?.search
                    ? resultCount(
                        source.result.search,
                        source.result.comparison_visible_count,
                      )
                    : null;
                  return (
                    <Fragment key={source.id}>
                      <div
                        data-message-id={source.id}
                        className={`message ${source.role}${needsInput ? " state-notice clarification" : ""}`}
                      >
                        {source.expandedResults && (
                          <p className="transcript-action">已顯示更多結果</p>
                        )}
                        {source.role === "assistant" ? (
                          <TurnHeading
                            current={source === latest}
                            label={
                              count
                                ? "搜尋結果"
                                : needsInput
                                  ? "補充搜尋條件"
                                  : "搜尋回覆"
                            }
                          />
                        ) : source.text ? (
                          <div className="message-label">你的搜尋</div>
                        ) : null}
                        {source.text && (
                          <p className="message-text">{source.text}</p>
                        )}
                        {source.stopped && (
                          <p className="transcript-action">已停止等待</p>
                        )}
                        {source.result && (
                          <TurnNotice
                            result={source.result}
                            hasEarlierResults={hasEarlierResults}
                          />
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
                                輸入資料集主題
                              </button>
                            )}
                            {override && (
                              <button
                                type="button"
                                className="search-anyway"
                                disabled={composerDisabled || isTraceBusy}
                                onClick={() =>
                                  void searchAnyway(previous.text, override)
                                }
                              >
                                仍要搜尋「{shortQuery(previous.text)}」
                              </button>
                            )}
                          </div>
                        )}
                        <FeedbackProvider report={source.reportInteraction}>
                          {source.result?.search &&
                          source.id !== latestResultId &&
                          !nextResult?.expandedResults ? (
                            <details
                              className="previous-results"
                              onToggle={(event) => {
                                const { open } = event.currentTarget;
                                setOpenResults((previous) => {
                                  const next = new Set(previous);
                                  if (open) next.add(source.id);
                                  else next.delete(source.id);
                                  return next;
                                });
                              }}
                            >
                              <summary>
                                查看這次的結果（{count?.count} {count?.label}）
                              </summary>
                              <Results
                                result={source.result}
                                report={source.reportInteraction}
                                anchor={source.id}
                                overview={source.overview}
                                showOverviewNote={
                                  source.id === latestOverviewId
                                }
                              />
                            </details>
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
                              onRelax={() =>
                                fillQuery(source.result!.state.topic)
                              }
                              onRetryOverview={() => retryOverview(source.id)}
                              conditionEditor={
                                conditionTurn?.conditionTools &&
                                conditionTurn.result
                                  ? {
                                      state: conditionTurn.result.state,
                                      tools: conditionTurn.conditionTools,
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
                              showMore={
                                source.id === conditionTurn?.id &&
                                source.result.status === "ok" &&
                                source.requestedTopK === DEFAULT_RESULT_LIMIT &&
                                source.result.search?.cards.length ===
                                  DEFAULT_RESULT_LIMIT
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
              {notice && (
                <div className={`state-notice ${notice.tone}`} role="alert">
                  <p>{notice.message}</p>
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
                        開始新搜尋並保留問題
                      </button>
                    )}
                    {canRetry && (
                      <button
                        ref={retryTurn}
                        onClick={() => {
                          if (
                            (composer.current?.getText() ?? "") ===
                            maintenanceDraftText
                          )
                            composer.current?.setText("");
                          void retry();
                        }}
                        disabled={
                          isRunning ||
                          isResetting ||
                          captureBlocked ||
                          access !== "ready"
                        }
                      >
                        重試這次搜尋
                      </button>
                    )}
                  </div>
                </div>
              )}
              <div
                className="composer-area"
                onKeyDown={(event) => {
                  if (
                    event.key !== "Escape" ||
                    !mapOpen ||
                    event.defaultPrevented
                  )
                    return;
                  event.preventDefault();
                  mapTrigger.current?.focus();
                  setMapDisclosure({ epoch, area: selectedArea, open: false });
                }}
              >
                <SearchComposer
                  control={composer}
                  disabled={composerDisabled}
                  placeholder={hasConversation ? "繼續追問…" : "想研究什麼？"}
                  onSubmit={(text) => void submit(text)}
                />
                <div className="map-controls">
                  <button
                    type="button"
                    ref={mapTrigger}
                    className="map-trigger show-more-results"
                    aria-expanded={mapOpen}
                    aria-controls="search-map-panel"
                    disabled={access !== "ready"}
                    onClick={() =>
                      setMapDisclosure({
                        epoch,
                        area: selectedArea,
                        open: !mapOpen,
                      })
                    }
                  >
                    地圖範圍
                  </button>
                  {!mapOpen && selectedAreaLabel && (
                    <span className="condition-chip condition-control selected-area">
                      <span>
                        {draftArea ? "下次搜尋地區" : "地區"}：
                        {selectedAreaLabel}
                      </span>
                      {(draftArea || placeId) && (
                        <button
                          type="button"
                          className="condition-remove"
                          aria-label={`清除地區：${selectedAreaLabel}`}
                          disabled={composerDisabled}
                          onClick={clearArea}
                        >
                          ×
                        </button>
                      )}
                    </span>
                  )}
                </div>
                <div id="search-map-panel" hidden={!mapOpen}>
                  {mapOpen && (
                    <Suspense fallback={<p role="status">載入地圖…</p>}>
                      <MapSearch
                        area={selectedArea}
                        staged={!!draftArea}
                        disabled={composerDisabled}
                        onSelect={selectArea}
                        onClear={draftArea || placeId ? clearArea : undefined}
                      />
                    </Suspense>
                  )}
                </div>
              </div>
              {!hasConversation && (
                <section className="examples" aria-label="搜尋主題">
                  {examples.map((example) => (
                    <button
                      key={example.query}
                      type="button"
                      disabled={composerDisabled}
                      aria-label={`${example.label}：填入搜尋範例`}
                      onClick={() => fillQuery(example.query)}
                    >
                      {example.label}
                    </button>
                  ))}
                </section>
              )}
            </div>
          </div>
        </main>
      </div>
      {showHelp && (
        <SearchHelp
          clock={clock}
          access={accessInfo}
          returnToSearch={returnToSearch}
          focusDestination={focusDestination}
        />
      )}
    </>
  );
}

createRoot(document.getElementById("root")!).render(
  location.pathname === "/privacy" ? (
    <Suspense fallback={null}>
      <PrivacyPage />
    </Suspense>
  ) : (
    <SearchApp />
  ),
);
