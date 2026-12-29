import { lazy, Suspense, useRef, useState } from "react";
import { createRoot } from "react-dom/client";

import { type Composer, SearchBox, searchWords } from "./composer";
import { HelpNote, helpPlace } from "./crisis-lines";
import { localize, useMessages } from "./locale";
import { useSearchSession } from "./search/session";
import { selectTurns } from "./search/turn-views";
import { SearchAccess, SiteNoticeBanner } from "./search-access";
import { useSearchFocus } from "./search-focus";
import {
  followMovedChapter,
  SearchHelp,
  useHelpNavigation,
} from "./search-help";
import { SearchNotice } from "./search-notice";
import { progressPhase, SearchProgress } from "./search-progress";
import { BrandMark, SiteFooter, SiteHeader, siteHref } from "./site-chrome";
import { siteFeaturesOf } from "./site-features";
import { TraceChoice } from "./trace-choice";
import { Transcript } from "./transcript";

import "./styles.css";

const PrivacyPage = lazy(() => import("./privacy/page"));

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
      turns.latestReply?.conditionEditor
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
