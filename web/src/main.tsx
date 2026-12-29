import type { ReactNode, RefObject } from "react";
import {
  lazy,
  Suspense,
  useEffect,
  useEffectEvent,
  useImperativeHandle,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import { createRoot } from "react-dom/client";
import TextareaAutosize from "react-textarea-autosize";

import { AgentChoice, useAgentTitle } from "./agents";
import type { Access } from "./api/endpoints";
import { followVisualViewport } from "./composer-viewport";
import { CopyText } from "./copy-link";
import { HelpNote, helpPlace } from "./crisis-lines";
import { isEnter } from "./enter-key";
import { examplesFor, getSiteAddress, localize, useMessages } from "./locale";
import { takeLinkedQuestion } from "./search/question-link";
import {
  MAX_QUERY_LENGTH,
  previousQuestion,
  questionStatus,
} from "./search/question-texts";
import { useSearchSession } from "./search/session";
import { followUpPlaceholder, selectTurns } from "./search/turn-views";
import { SearchAccess, SiteNoticeBanner } from "./search-access";
import {
  followMovedChapter,
  SearchHelp,
  useHelpNavigation,
} from "./search-help";
import {
  progressPhase,
  RetryCountdown,
  SearchProgress,
  useRetryCountdown,
} from "./search-progress";
import {
  besideSearch,
  BrandMark,
  SiteFooter,
  SiteHeader,
  siteHref,
} from "./site-chrome";
import { siteFeaturesOf } from "./site-features";
import { TraceChoice } from "./trace-choice";
import { Transcript } from "./transcript";

import "./styles.css";

const PrivacyPage = lazy(() => import("./privacy/page"));

type Composer = {
  focus: () => void;
  setText: (text: string) => void;
  getText: () => string | undefined;
};

type Queue = {
  sendWhenReady: string | undefined;
  setSendWhenReady: (pending: string | undefined) => void;
};

function SearchComposer({
  control,
  queue,
  label,
  disabled,
  drafting,
  placeholder,
  setFilled,
  onSubmit,
}: {
  control: RefObject<Composer | null>;
  queue: Queue;
  label?: string;
  disabled: boolean;
  drafting: Search["drafting"];
  placeholder: string;
  setFilled: Search["setFilled"];
  onSubmit: (text: string) => void;
}) {
  const m = useMessages();
  const input = useRef<HTMLTextAreaElement>(null);
  const composing = useRef(false);
  const [text, showText] = useState<string>();
  const { sendWhenReady, setSendWhenReady } = queue;
  function setText(value: string) {
    showText(value);
    setFilled(!!value);
  }
  function endComposition() {
    composing.current = false;
  }
  useImperativeHandle(control, () => ({
    focus: () => input.current?.focus(),
    setText(value) {
      setSendWhenReady(undefined);
      setText(value);
    },
    getText: () => (text === undefined ? undefined : input.current?.value),
  }));
  const value = text ?? "";
  const status = questionStatus(value);
  const tooLong = status === "tooLong";
  const canSubmit = !disabled && status === "ready";
  // Enter during the access check sends the question once the check is over.
  function sendOrQueue(field: HTMLTextAreaElement) {
    if (drafting !== "access") field.form?.requestSubmit();
    else if (questionStatus(field.value) === "ready") {
      // An input method can change the box without telling React.
      setText(field.value);
      setSendWhenReady(field.value);
    }
  }
  useEffect(() => {
    if (sendWhenReady && !disabled) input.current?.form?.requestSubmit();
  }, [sendWhenReady, disabled]);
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
          const field = input.current;
          if (disabled || !field) return;
          // Let the answer take focus unless the visitor returns to type.
          field.blur();
          const visible = field.value;
          if (
            questionStatus(visible) !== "ready" ||
            (sendWhenReady && visible !== sendWhenReady)
          ) {
            setSendWhenReady(undefined);
            setText(visible);
            field.focus();
            return;
          }
          setText("");
          setSendWhenReady(undefined);
          onSubmit(visible);
        }}
      >
        <TextareaAutosize
          ref={input}
          id="search-input"
          name="input"
          autoComplete="off"
          enterKeyHint="search"
          value={value}
          onCompositionStart={() => {
            composing.current = true;
            setSendWhenReady(undefined);
          }}
          onCompositionEnd={endComposition}
          onBlur={endComposition}
          onChange={(event) => {
            setText(event.currentTarget.value);
            setSendWhenReady(undefined);
          }}
          onKeyDown={(event) => {
            // Safari can omit compositionend after a dead key. The first
            // plain key clears the flag but could still finish a candidate.
            const wasComposing = composing.current;
            if (!event.nativeEvent.isComposing) endComposition();
            if (!isEnter(event) || event.shiftKey) return;
            if (event.ctrlKey || event.altKey || event.metaKey) return;
            event.preventDefault();
            if (event.repeat || wasComposing) return;
            sendOrQueue(event.currentTarget);
          }}
          aria-label={label ?? m.composerInput}
          aria-invalid={tooLong || undefined}
          aria-describedby={tooLong ? "query-length-error" : undefined}
          placeholder={placeholder}
          disabled={disabled && !drafting}
        />
        <button
          type="submit"
          className="primary-action"
          disabled={!canSubmit}
          aria-label={m.composerSubmit}
        >
          <svg viewBox="0 0 24 24" aria-hidden="true">
            <path d="M12 19V5m-6 6 6-6 6 6" />
          </svg>
        </button>
      </form>
    </>
  );
}

type Search = ReturnType<typeof useSearchSession>;
type Control = RefObject<Composer | null>;

function useSearchFocus(
  composer: Control,
  draft: Search["draft"],
  epoch: number,
  running: boolean,
  showHelp: boolean,
  replied: boolean,
  { alternate, swap }: Pick<Search, "alternate" | "swap">,
) {
  const pending = useRef(false);
  const retry = useRef<HTMLButtonElement>(null);
  const restart = useRef<HTMLButtonElement>(null);
  const afterReset = useRef(false);
  const stopped = useRef(false);
  const editing = useRef(false);

  useLayoutEffect(() => {
    const box = composer.current;
    if (!box || !draft) return;
    const text = box.getText();
    if (!text || text === draft.clear) box.setText(draft.text);
  }, [composer, draft]);

  useLayoutEffect(() => {
    if (!afterReset.current) return;
    afterReset.current = false;
    composer.current?.focus();
  }, [composer, epoch]);

  function focusAfterFailure(wasEditing: boolean) {
    const fallback = wasEditing
      ? document.querySelector<HTMLElement>(".condition-tools")
      : composer.current;
    const button = retry.current?.disabled ? null : retry.current;
    (button ?? restart.current ?? fallback)?.focus();
  }

  const focusFallback = useEffectEvent((wasEditing: boolean) => {
    if (!replied && document.activeElement === document.body)
      focusAfterFailure(wasEditing);
  });

  useLayoutEffect(() => {
    if (running) {
      pending.current = true;
      return;
    }
    if (showHelp || !pending.current) return;
    pending.current = false;
    const wasEditing = editing.current;
    editing.current = false;
    if (stopped.current) {
      stopped.current = false;
      (restart.current ?? composer.current)?.focus();
      return;
    }
    focusFallback(wasEditing);
  }, [composer, running, showHelp, replied]);

  const linked = useRef<string | undefined>(undefined);
  const fillFromLink = useEffectEvent(() => {
    const question = takeLinkedQuestion(MAX_QUERY_LENGTH);
    const box = composer.current;
    if (!question || !box) return;
    if (box.getText() === question) return;
    // An untouched link leaves the draft behind the switch. An edit
    // becomes the newest draft, just as it does on submission.
    const untouched = box.getText() === linked.current;
    linked.current = question;
    if (alternate?.text === question) box.setText(swap());
    else if (alternate?.isDraft && untouched) box.setText(question);
    else box.setText(swap(previousQuestion({ text: question })));
  });

  useEffect(() => {
    fillFromLink();
    window.addEventListener("hashchange", fillFromLink);
    return () => {
      window.removeEventListener("hashchange", fillFromLink);
    };
  }, [composer]);

  return {
    retry,
    restart,
    expectReset() {
      afterReset.current = true;
    },
    expectStop() {
      stopped.current = true;
    },
    expectEdit() {
      editing.current = true;
    },
  };
}

function searchWords(
  m: ReturnType<typeof useMessages>,
  access: Access | null,
  turns: ReturnType<typeof selectTurns>,
) {
  const literal = siteFeaturesOf(access?.trace_policy).literal_search;
  return {
    literal,
    placeholder: turns.latest
      ? followUpPlaceholder(turns, m)
      : m.searchPlaceholder,
    subtitle: literal ? m.literal.label : m.homeSubtitle,
    label: literal ? m.literal.label : undefined,
    examples: examplesFor(m, literal),
  };
}

function SearchBox({
  composer,
  queue,
  words,
  drafting,
  alternate,
  switchText,
  agents,
  agent,
  setAgent,
  setFilled,
  disabled,
  submit,
  hasConversation,
  fillQuery,
}: {
  composer: Control;
  queue: Queue;
  words: ReturnType<typeof searchWords>;
  drafting: Search["drafting"];
  alternate: Search["alternate"];
  switchText: () => void;
  agents: Access["agents"];
  agent?: string;
  setAgent: Search["setAgent"];
  setFilled: Search["setFilled"];
  disabled: boolean;
  submit: Search["submit"];
  hasConversation: boolean;
  fillQuery: (query: string) => void;
}) {
  const m = useMessages();
  const titleOf = useAgentTitle();
  const asked = agents?.find(({ name }) => name === agent);
  const { examples, label } = words;
  function prompt() {
    if (drafting === "turn") return "";
    if (label) return label;
    if (asked) return m.agentPlaceholder(titleOf(asked.title));
    return words.placeholder;
  }
  const area = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    if (hasConversation && area.current)
      return followVisualViewport(area.current);
    return undefined;
  }, [hasConversation]);
  return (
    <>
      <div ref={area} className="composer-area">
        {alternate && !drafting && (
          <button
            type="button"
            className="pill switch-question"
            disabled={disabled}
            onClick={switchText}
          >
            {alternate.isDraft ? m.editDraft : m.editPreviousQuestion}
            <span>{alternate.text}</span>
          </button>
        )}
        <SearchComposer
          control={composer}
          queue={queue}
          label={label}
          disabled={disabled}
          drafting={drafting}
          placeholder={prompt()}
          setFilled={setFilled}
          onSubmit={(text) => void submit(text)}
        />
        {agents && (
          <AgentChoice
            agents={agents}
            chosen={agent}
            disabled={disabled}
            onChoose={(name) => {
              setAgent(name);
              composer.current?.focus();
            }}
          />
        )}
      </div>
      {!hasConversation && examples.length > 0 && (
        <section className="examples" aria-label={m.searchExamplesRegion}>
          {examples.map((example) => (
            <button
              key={example}
              type="button"
              className="pill"
              disabled={disabled && drafting !== "access"}
              aria-label={m.fillExample(example)}
              onClick={() => {
                setAgent(undefined);
                fillQuery(example);
              }}
            >
              {example}
            </button>
          ))}
        </section>
      )}
    </>
  );
}

type NoticeProps = {
  notice: Search["notice"];
  catalogFile: boolean;
  canKeepText: boolean;
  resetButton?: ReactNode;
  disabled: boolean;
  deletionWarning: boolean;
  checkingReply: boolean;
  checkReply: Search["checkReply"];
  restart: RefObject<HTMLButtonElement | null>;
  retry: RefObject<HTMLButtonElement | null>;
  onRestart: () => void;
  onRetry: () => void;
};

function busyCatalogLink(props: NoticeProps, label: string) {
  if (!props.catalogFile || props.checkingReply || !props.notice?.retry?.busy)
    return null;
  return (
    <p>
      <a className="text-action" href="/catalog" {...besideSearch(true)}>
        {label}
      </a>
    </p>
  );
}

function SearchNotice(props: NoticeProps) {
  const m = useMessages();
  const { notice, deletionWarning } = props;
  const message = props.checkingReply
    ? m.reconnectHint
    : notice && localize(notice.message, m);
  const text = [deletionWarning && m.resetUnconfirmed, message]
    .filter(Boolean)
    .join(" ");
  const tone = notice?.tone ?? "error";
  return (
    <div className={text ? `state-notice ${tone}` : "sr-only"}>
      <p role="alert">{text}</p>
      {busyCatalogLink(props, m.busyCatalog)}
      {notice && (
        <NoticeActions {...props} notice={notice} key={notice.retry?.until} />
      )}
    </div>
  );
}

function ResetActions({
  notice,
  canKeepText,
  resetButton,
  restart,
  checkingReply,
  checkReply,
  onRestart,
}: NoticeProps) {
  const m = useMessages();
  return (
    <>
      {resetButton}
      {canKeepText && (
        <button className="pill" ref={restart} onClick={onRestart}>
          {m.restartKeepQuestion}
        </button>
      )}
      {notice?.reset?.lookup && (
        <button
          className="pill"
          onClick={() => void checkReply()}
          disabled={checkingReply}
        >
          {m.checkReply}
        </button>
      )}
    </>
  );
}

function NoticeActions(
  props: NoticeProps & { notice: NonNullable<Search["notice"]> },
) {
  const { notice, disabled, retry, onRetry } = props;
  const m = useMessages();
  const until = notice.retry?.until;
  const alternatives = notice.retry?.alternatives;
  const left = useRetryCountdown(until);
  const waiting = left > 0;
  return (
    <>
      {until != null && <RetryCountdown left={left} />}
      <div className="notice-actions">
        {notice.reset && <ResetActions {...props} />}
        {notice.resume && (
          <button className="pill" ref={retry} onClick={onRetry}>
            {m.retryReload}
          </button>
        )}
        {notice.retry && (
          <button
            className="pill"
            ref={retry}
            onClick={onRetry}
            disabled={disabled || waiting}
          >
            {m.retrySearch}
          </button>
        )}
        {alternatives && (
          <>
            {alternatives.question && (
              <CopyText
                text={alternatives.question}
                label={m.copyQuestion}
                labelByHand={m.copyQuestionByHand}
              />
            )}
            <a
              className="text-action"
              href={getSiteAddress()}
              target="_blank"
              rel="noopener noreferrer"
            >
              {m.openSourceCatalog} <span aria-hidden="true">↗</span>
            </a>
          </>
        )}
      </div>
    </>
  );
}

function SearchApp() {
  const m = useMessages();
  const { showHelp, helpPath, helpLink, openHelp, returnToSearch } =
    useHelpNavigation();
  const composer = useRef<Composer>(null);
  const {
    sendWhenReady,
    setSendWhenReady,
    messages,
    versions,
    canExportSnapshot,
    isRunning,
    stopWaiting,
    waiting,
    deletionWarning,
    trace,
    hasSession,
    isOwnRecord,
    countVersion,
    withdrawTrace,
    notice,
    checkingReply,
    checkReply,
    mustReset,
    clock,
    epoch,
    access,
    draft,
    drafting,
    alternate,
    swap,
    canKeepText,
    setFilled,
    editQuestion,
    disabled: composerDisabled,
    retry,
    reset,
    submit,
    searchAnyway,
    searchInstead,
    agent,
    setAgent,
    filterWaiting,
    editConditions,
    retryOverview,
    expiring,
  } = useSearchSession(showHelp, () => composer.current?.getText());

  const { info: accessInfo, verification } = access;
  const [openResults, setOpenResults] = useState<Set<string>>(() => new Set());
  const turns = selectTurns(messages, openResults);
  const words = searchWords(m, accessInfo, turns);
  const focus = useSearchFocus(
    composer,
    draft,
    epoch,
    isRunning,
    showHelp,
    turns.latest?.role === "assistant",
    { alternate, swap },
  );
  const hasConversation = messages.length > 0;
  const showReset = [hasConversation, sendWhenReady, alternate, isRunning].some(
    Boolean,
  );
  const resetButton = () => (
    <button
      className="primary-action reset"
      onClick={() => {
        focus.expectReset();
        reset();
      }}
    >
      {notice?.resume ? m.startNewSearch : m.newSearch}
    </button>
  );
  function fillQuery(query: string) {
    composer.current?.setText(query);
    composer.current?.focus();
  }

  const help = helpPlace(messages);
  function conditionAccess() {
    return (
      verification?.condition &&
      turns.latestResult &&
      turns.conditionTurn?.conditionEditor
    );
  }
  const showConditionAccess = conditionAccess();

  function renderAccess() {
    if (notice?.resume && access.status === "unavailable") return null;
    return (
      <SearchAccess
        status={access.status}
        stop={
          access.stop &&
          (() => {
            setSendWhenReady(undefined);
            access.stop?.();
          })
        }
        sendWhenReady={!!sendWhenReady}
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
  }
  const accessNotice = renderAccess();
  const phase = isRunning ? progressPhase(waiting, m) : "";
  const progress = isRunning && (
    <SearchProgress
      visible={!showHelp}
      canDraft={drafting === "turn"}
      phase={phase}
      waiting={waiting}
      onStop={() => {
        focus.expectStop();
        stopWaiting();
      }}
    />
  );
  function header() {
    const siteNotice = accessInfo?.site_notice;
    return (
      <>
        <a
          className="skip-search"
          href="#search-input"
          hidden={composerDisabled && !drafting}
          onClick={(event) => {
            event.preventDefault();
            composer.current?.focus();
          }}
        >
          {m.skipSearch}
        </a>
        <SiteHeader
          hasBrand={hasConversation}
          mainAction={showReset && resetButton()}
        >
          {access.status === "ready" && (
            <TraceChoice
              key={epoch}
              policy={accessInfo?.trace_policy}
              selected={trace.isChosen}
              setSelected={trace.setChosen}
              trace={trace.status}
              error={trace.error ? m[trace.error] : ""}
              hasSession={hasSession}
              isOwnRecord={isOwnRecord}
              locked={isRunning || mustReset}
              withdrawing={trace.isWithdrawing}
              withdraw={withdrawTrace}
            />
          )}
          <a
            className="text-action help-link"
            href={siteHref(helpPath)}
            ref={helpLink}
            onClick={openHelp}
          >
            {m.help}
          </a>
        </SiteHeader>
        <div className="site-notice-slot">
          {siteNotice && (
            <SiteNoticeBanner
              key={JSON.stringify(siteNotice)}
              notice={siteNotice}
              onDismiss={() => {
                composer.current?.focus();
              }}
            />
          )}
        </div>
      </>
    );
  }

  function verificationReset() {
    return !showReset && verification && (verification.query || hasSession);
  }

  function notices() {
    return (
      <>
        {!showHelp && !showConditionAccess && accessNotice}
        {verificationReset() && (
          <div className="notice-actions">{resetButton()}</div>
        )}
        {notice && help && !help.reply && <HelpNote />}
        <SearchNotice
          notice={notice}
          catalogFile={siteFeaturesOf(accessInfo?.trace_policy).catalog_file}
          canKeepText={canKeepText}
          resetButton={!showReset && resetButton()}
          disabled={composerDisabled}
          deletionWarning={deletionWarning}
          checkingReply={checkingReply}
          checkReply={checkReply}
          restart={focus.restart}
          retry={focus.retry}
          onRestart={() => {
            focus.expectReset();
            reset(true);
          }}
          onRetry={retry}
        />
      </>
    );
  }

  function announceHelp() {
    return !!(!isRunning && help?.isNew && (help.reply || notice));
  }

  function transcript() {
    const transcriptDisabled = composerDisabled || filterWaiting;
    return (
      <Transcript
        literal={words.literal}
        operatorEmail={accessInfo?.trace_policy?.operator?.email}
        turns={turns}
        setOpenResults={setOpenResults}
        versions={versions}
        countVersion={countVersion}
        progress={progress}
        phase={phase}
        helpReply={help?.reply}
        announceHelp={announceHelp()}
        conditionNotice={showConditionAccess ? accessNotice : undefined}
        disabled={transcriptDisabled}
        fillQuery={(text, exact, phrase) => {
          fillQuery(editQuestion(text, exact, phrase));
        }}
        editConditions={editConditions}
        editCurrent={(edit, label, onReject) => {
          focus.expectEdit();
          return editConditions(edit, label, onReject);
        }}
        retryOverview={retryOverview}
        expiring={expiring}
        canExportSnapshot={canExportSnapshot}
        searchInstead={searchInstead}
        searchAnyway={searchAnyway}
      />
    );
  }

  return (
    <>
      <div
        className={`app-shell ${hasConversation ? "has-conversation" : "home"}`}
        hidden={showHelp}
      >
        {header()}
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
                  <p className="home-subtitle">{words.subtitle}</p>
                </div>
              )}
              {transcript()}
              {notices()}
              <SearchBox
                words={words}
                composer={composer}
                queue={{ sendWhenReady, setSendWhenReady }}
                drafting={drafting}
                alternate={alternate}
                switchText={() => {
                  fillQuery(swap());
                }}
                agents={accessInfo?.agents}
                agent={agent}
                setAgent={setAgent}
                setFilled={setFilled}
                disabled={composerDisabled}
                submit={submit}
                hasConversation={hasConversation}
                fillQuery={fillQuery}
              />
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

const root = document.getElementById("root");
if (root && !followMovedChapter())
  createRoot(root).render(
    location.pathname === "/privacy" ? (
      <Suspense fallback={null}>
        <PrivacyPage />
      </Suspense>
    ) : (
      <SearchApp />
    ),
  );
