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
import { useSearchSession } from "./search/session";
import type { SearchMessage } from "./search/session";
import { Results, TurnNotice } from "./search-results";
import { RetryCountdown, SearchProgress } from "./search-progress";
import { SearchAccess } from "./search-access";
import { TraceChoice } from "./trace-choice";
import searchSymbol from "./assets/search-symbol.svg?no-inline";
import "./styles.css";

const DEFAULT_RESULT_LIMIT = 10;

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

function SearchHelp({ clock }: { clock: string | null }) {
  return (
    <details className="usage-notes header-disclosure" name="search-header">
      <summary>說明</summary>
      <div className="header-panel">
        <p>
          每次搜尋暫存 30 分鐘，最多 20
          輪。不建立永久對話記憶；重新整理或「新搜尋」即可重新開始。另行選擇提供的測試紀錄依告知期限保存，可在本次搜尋有效期間撤回；到期或重整後請聯絡維護者。
        </p>
        <p>
          可追問主題、資料涵蓋時間或格式。目前不提供附近、距離篩選或檔案內文問答。AI
          摘要上的編號可跳到對應的資料集。
        </p>
        <p>資料來源：公開資料集說明，以及已收錄的 CSV 欄位與 PDF 文字節錄。</p>
        <p>地名以文字比對。日期指資料涵蓋的期間。</p>
        <p>下載清單包含本輪列出的資料集（含已收合的結果）。</p>
        <p>
          年份可寫「民國111年」或「西元2022年」。農曆日期僅作文字搜尋，不換算或套用日期篩選。
        </p>
        {clock && <p>本次參考日：{clock}</p>}
      </div>
    </details>
  );
}

function SearchApp() {
  const [topK, setTopK] = useState(DEFAULT_RESULT_LIMIT);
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
    error,
    mustReset,
    clock,
    epoch,
    access,
    accessInfo,
    errorAction,
    canRetry,
    retryAt,
    retry,
    reset,
    submit,
    editConditions,
    recheckAccess,
    retryOverview,
  } = useSearchSession(topK);

  useEffect(() => {
    setTopK(DEFAULT_RESULT_LIMIT);
  }, [epoch]);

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
    access !== "ready";
  const hasConversation = messages.length > 0;
  const resultLimit = (
    <label className="result-limit">
      結果數
      <select
        value={topK}
        disabled={composerDisabled}
        onChange={(event) => setTopK(Number(event.target.value))}
      >
        {[5, 10, 20].map((k) => (
          <option key={k}>{k}</option>
        ))}
      </select>
    </label>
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
  return (
    <AssistantRuntimeProvider runtime={runtime}>
      <div
        className={`app-shell ${hasConversation ? "has-conversation" : "home"}`}
      >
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
            <SearchHelp clock={clock} />
            <button
              className="reset"
              onClick={reset}
              disabled={isRunning || isTraceBusy || isResetting}
            >
              ＋ 新搜尋
            </button>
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
              <SearchAccess
                status={access}
                info={accessInfo}
                recheck={recheckAccess}
              />
              <p className="sr-only" aria-live="polite" aria-atomic="true">
                {announcement}
              </p>
              <div className="transcript" aria-label="本次搜尋對話">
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
                                      onEdit: (edit, label) => {
                                        restoreConditions.current = true;
                                        void editConditions(edit, label);
                                      },
                                    }
                                  : undefined
                              }
                              controls={
                                source.id === latestResultId
                                  ? resultLimit
                                  : undefined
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
              {error && (
                <div className="state-notice error" role="alert">
                  <p>{error}</p>
                  {retryAt !== null && <RetryCountdown until={retryAt} />}
                  <div className="error-actions">
                    {errorAction === "verify" && (
                      <a
                        href="/verify"
                        target="_blank"
                        rel="noopener noreferrer"
                      >
                        完成瀏覽器驗證 ↗
                      </a>
                    )}
                    {canRetry && (
                      <button
                        onClick={retry}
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
                  {hasConversation && !latestResultId && resultLimit}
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
                      aria-label={example.query}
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
    </AssistantRuntimeProvider>
  );
}

createRoot(document.getElementById("root")!).render(<SearchApp />);
