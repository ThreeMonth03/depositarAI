import { useEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import {
  AssistantRuntimeProvider,
  ComposerPrimitive,
  MessagePrimitive,
  ThreadPrimitive,
  useExternalStoreRuntime,
} from "@assistant-ui/react";
import type { AppendMessage, ThreadMessageLike } from "@assistant-ui/react";
import { DEFAULT_RESULT_LIMIT, useSearchSession } from "./search/session";
import type { SearchMessage } from "./search/session";
import { Results, TurnNotice } from "./search-results";
import { RetryCountdown, SearchProgress } from "./search-progress";
import { SearchAccess, SiteNoticeBanner } from "./search-access";
import { SearchHelp, useHelpNavigation } from "./search-help";
import { TraceChoice } from "./trace-choice";
import searchSymbol from "./assets/search-symbol.svg?no-inline";
import "./styles.css";

const convertMessage = (message: SearchMessage): ThreadMessageLike => ({
  id: message.id,
  role: message.role,
  content: [{ type: "text", text: message.text }],
});
const examples = [
  {
    label: "河川水質",
    query: "找河川水質觀測資料",
  },
  {
    label: "氣候變遷",
    query: "找 2020 到 2025 年的氣候資料",
  },
  {
    label: "土地利用",
    query: "找土地利用的 CSV 資料",
  },
  { label: "颱風路徑", query: "找颱風路徑資料" },
];

function SearchApp() {
  const { showHelp, helpPath, helpLink, openHelp, returnToSearch } =
    useHelpNavigation();
  const [openResults, setOpenResults] = useState<Set<string>>(() => new Set());
  const {
    messages,
    canExportSnapshot,
    isRunning,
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
    retryVerification,
    confirmVerification,
    cancelVerification,
    canRetry,
    maintenanceDraftText,
    retryAt,
    retry,
    reset,
    submit,
    editConditions,
    recheckAccess,
    retryOverview,
  } = useSearchSession(showHelp);

  // The input is disabled during a turn, which drops keyboard focus to <body>.
  // Return it only if the user submitted from the input and nothing else took it.
  const composer = useRef<HTMLTextAreaElement>(null);
  const submittedFromInput = useRef(false);
  const restoreFocus = useRef(false);
  const restoreConditions = useRef(false);

  async function onNew(message: AppendMessage) {
    const text = message.content
      .filter((part) => part.type === "text")
      .map((part) => part.text)
      .join(" ")
      .trim();
    submittedFromInput.current = document.activeElement === composer.current;
    await submit(text);
  }

  useEffect(() => {
    if (isRunning) {
      restoreFocus.current = submittedFromInput.current;
      submittedFromInput.current = false;
    } else if (restoreFocus.current) {
      restoreFocus.current = false;
      if (document.activeElement === document.body) composer.current?.focus();
    }
    if (!isRunning && restoreConditions.current) {
      restoreConditions.current = false;
      if (document.activeElement === document.body)
        document.querySelector<HTMLElement>(".condition-tools")?.focus();
    }
  }, [isRunning]);

  const runtime = useExternalStoreRuntime({
    messages,
    convertMessage,
    isRunning,
    onNew,
  });
  useEffect(() => {
    if (draft === null) return;
    const composer = runtime.thread.composer;
    if (draft === maintenanceDraftText && composer.getState().text) return;
    composer.setText(draft);
  }, [draft, maintenanceDraftText, runtime]);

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
      onClick={reset}
      disabled={isRunning || isTraceBusy || isResetting}
    >
      ＋ 新搜尋
    </button>
  );
  // Announce the clarification and its condition status together.
  const latest = messages[messages.length - 1];
  const conditionTurn = newestFirst.find(
    (message) => message.role === "assistant",
  );
  const announcement =
    latest?.role === "assistant" &&
    latest.result?.status === "clarification_required"
      ? `${latest.text} 新條件尚未套用。`
      : "";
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
        retryVerification(runtime.thread.composer.getState().text)
      }
      confirmVerification={confirmVerification}
      cancelVerification={cancelVerification}
      recheck={recheckAccess}
    />
  );
  return (
    <AssistantRuntimeProvider runtime={runtime}>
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
          {hasConversation && (
            <a className="wordmark" href="/" aria-label="depositar AI 首頁">
              <img src={searchSymbol} alt="" width="32" height="32" />
              <span>depositar AI</span>
            </a>
          )}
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
          <ThreadPrimitive.Root className="thread" key={epoch}>
            <ThreadPrimitive.Viewport className="viewport" autoScroll={false}>
              {hasConversation ? (
                <h1 className="sr-only">depositar AI</h1>
              ) : (
                <div className="home-brand">
                  <h1 className="home-title" aria-labelledby="home-name">
                    <a href="/" aria-label="depositar AI 首頁">
                      <img src={searchSymbol} alt="" width="64" height="64" />
                      <span id="home-name">
                        depositar <span className="brand-accent">AI</span>
                      </span>
                    </a>
                  </h1>
                  <p className="home-subtitle">
                    用一句話搜尋 depositar 的研究資料
                  </p>
                </div>
              )}
              <p className="sr-only" aria-live="polite" aria-atomic="true">
                {announcement}
              </p>
              <div
                className="transcript"
                role="group"
                aria-label="本次搜尋對話"
              >
                <ThreadPrimitive.Messages>
                  {({ message }) => {
                    const position = messages.findIndex(
                      (m) => m.id === message.id,
                    );
                    const source = messages[position];
                    const hasEarlierResults = messages
                      .slice(0, position)
                      .some((m) => m.result?.search);
                    const needsInput =
                      source?.result?.status === "clarification_required";
                    return (
                      <MessagePrimitive.Root
                        className={`message ${message.role}${needsInput ? " state-notice clarification" : ""}`}
                      >
                        {source?.text && (
                          <div className="message-label">
                            {message.role === "user"
                              ? "你的搜尋"
                              : "depositar AI"}
                          </div>
                        )}
                        <MessagePrimitive.Parts
                          components={{
                            Text: ({ text }) =>
                              text ? (
                                <p className="message-text">{text}</p>
                              ) : null,
                          }}
                        />
                        {source?.result && (
                          <TurnNotice
                            result={source.result}
                            hasEarlierResults={hasEarlierResults}
                          />
                        )}
                        {source?.result?.search &&
                        source.id !== latestResultId ? (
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
                              查看這次的 {source.result.search.cards.length}{" "}
                              筆結果
                            </summary>
                            <Results
                              result={source.result}
                              anchor={source.id}
                              overview={source.overview}
                              showOverviewNote={source.id === latestOverviewId}
                            />
                          </details>
                        ) : (
                          source?.result && (
                            <Results
                              result={source.result}
                              exportSnapshot={source.exportSnapshot ?? null}
                              canExportSnapshot={canExportSnapshot}
                              anchor={source.id}
                              overview={source.overview}
                              showOverviewNote={source.id === latestOverviewId}
                              onRetryOverview={() => retryOverview(source.id)}
                              conditionEditor={
                                source.id === latestResultId &&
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
                          )
                        )}
                      </MessagePrimitive.Root>
                    );
                  }}
                </ThreadPrimitive.Messages>
              </div>
              {isRunning && <SearchProgress waiting={waiting} />}
              {!showHelp && !showConditionAccess && accessNotice}
              {!hasConversation &&
                verification &&
                (verification.query || hasSession) && (
                  <div className="notice-actions">{resetButton}</div>
                )}
              {notice && (
                <div className={`state-notice ${notice.tone}`} role="alert">
                  <p>{notice.message}</p>
                  {retryAt !== null && <RetryCountdown until={retryAt} />}
                  <div className="notice-actions">
                    {!hasConversation && mustReset && resetButton}
                    {canRetry && (
                      <button
                        onClick={() => {
                          if (
                            runtime.thread.composer.getState().text ===
                            maintenanceDraftText
                          )
                            runtime.thread.composer.setText("");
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
              <ThreadPrimitive.ViewportFooter className="composer-area">
                <ComposerPrimitive.Root className="composer">
                  <ComposerPrimitive.Input
                    ref={composer}
                    aria-label="搜尋或追問"
                    placeholder={hasConversation ? "繼續追問…" : "想研究什麼？"}
                    maxLength={512}
                    disabled={composerDisabled}
                  />
                  <ComposerPrimitive.Send
                    disabled={composerDisabled}
                    aria-label="送出搜尋"
                  >
                    <span aria-hidden="true">↑</span>
                  </ComposerPrimitive.Send>
                </ComposerPrimitive.Root>
              </ThreadPrimitive.ViewportFooter>
              {!hasConversation && (
                <section className="examples" aria-label="搜尋主題">
                  {examples.map((example) => (
                    <ThreadPrimitive.Suggestion
                      key={example.query}
                      prompt={example.query}
                      send
                      disabled={composerDisabled}
                      aria-label={`${example.label}：${example.query}`}
                    >
                      {example.label}
                    </ThreadPrimitive.Suggestion>
                  ))}
                </section>
              )}
            </ThreadPrimitive.Viewport>
          </ThreadPrimitive.Root>
        </main>
      </div>
      {showHelp && (
        <SearchHelp
          clock={clock}
          access={accessInfo}
          returnToSearch={returnToSearch}
        />
      )}
    </AssistantRuntimeProvider>
  );
}

createRoot(document.getElementById("root")!).render(<SearchApp />);
