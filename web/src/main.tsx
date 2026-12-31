import { lazy, Suspense, useRef, useState } from "react";
import { createRoot } from "react-dom/client";

import { type Composer, SearchBox, searchWords } from "./composer";
import { HelpNote, helpPlace } from "./crisis-lines";
import { useMessages } from "./locale";
import { useSearchSession } from "./search/session";
import { selectTurns } from "./search/turn-views";
import { SearchAccess, SiteNoticeBanner } from "./search-access";
import { LockReason } from "./search-button";
import { KeepFocus, useSearchFocus } from "./search-focus";
import {
  followMovedChapter,
  SearchHelp,
  useHelpNavigation,
} from "./search-help";
import { SearchNotice } from "./search-notice";
import { progressPhase, SearchProgress } from "./search-progress";
import { BrandMark, SiteFooter, SiteHeader, siteHref } from "./site-chrome";
import { TraceChoice } from "./trace-choice";
import { Transcript } from "./transcript";

import "./styles.css";

const PrivacyPage = lazy(() => import("./privacy/page"));

function SearchApp() {
  const m = useMessages();
  const { showHelp, helpPath, helpLink, openHelp, returnToSearch } =
    useHelpNavigation();
  const composer = useRef<Composer>(null);
  const search = useSearchSession(showHelp, () => composer.current?.getText());
  const {
    messages,
    isRunning,
    waiting,
    trace,
    hasSession,
    notice,
    epoch,
    access,
    alternate,
    reset,
    editConditions,
  } = search;
  const { info: accessInfo, verification } = access;
  const [openResults, setOpenResults] = useState<Set<string>>(() => new Set());
  const turns = selectTurns(messages, openResults);
  const words = searchWords(m, accessInfo, turns);
  const focus = useSearchFocus(
    search,
    composer,
    showHelp,
    turns.latest?.role === "assistant",
  );
  const hasConversation = messages.length > 0;
  const showReset = [
    hasConversation,
    search.pressed?.goesOut,
    alternate,
    isRunning,
  ].some(Boolean);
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
    // The box can keep its words while they go to somebody else.
    search.setPressed(undefined);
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
    return <SearchAccess search={search} />;
  }
  const accessNotice = renderAccess();
  const phase = isRunning ? progressPhase(waiting, m) : "";
  const progress = isRunning && (
    <SearchProgress
      visible={!showHelp}
      hasNotice={!!search.pressed}
      canDraft={search.sending === "running"}
      phase={phase}
      waiting={waiting}
      onStop={() => {
        focus.expectStop();
        search.stopWaiting();
      }}
    />
  );
  function header() {
    const siteNotice = accessInfo?.site_notice;
    return (
      <>
        <a
          className="pill skip-search"
          href="#search-input"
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
              isOwnRecord={search.isOwnRecord}
              locked={isRunning || search.mustReset}
              withdrawing={trace.isWithdrawing}
              withdraw={search.withdrawTrace}
            />
          )}
          <a
            className="pill help-link"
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
          search={search}
          focus={focus}
          resetButton={!showReset && resetButton()}
        />
      </>
    );
  }

  function announceHelp() {
    return !!(!isRunning && help?.isNew && (help.reply || notice));
  }

  function transcript() {
    return (
      <Transcript
        literal={words.literal}
        operatorEmail={accessInfo?.trace_policy?.operator?.email}
        sitePages={{ policy: accessInfo?.trace_policy, openHelp }}
        turns={turns}
        setOpenResults={setOpenResults}
        versions={search.versions}
        countVersion={search.countVersion}
        progress={progress}
        phase={phase}
        helpReply={help?.reply}
        announceHelp={announceHelp()}
        conditionNotice={showConditionAccess ? accessNotice : undefined}
        disabled={search.sending !== "now" || search.filterWait > 0}
        filterWait={search.filterWait}
        editLocked={search.editLocked}
        fillQuery={(text, exact, phrase) => {
          fillQuery(search.editQuestion(text, exact, phrase));
        }}
        editConditions={editConditions}
        editCurrent={(edit, label, onReject) => {
          focus.expectEdit();
          return editConditions(edit, label, onReject);
        }}
        retryOverview={search.retryOverview}
        expiring={search.expiring}
        canExportSnapshot={search.canExportSnapshot}
        searchInstead={search.searchInstead}
        searchAnyway={search.searchAnyway}
      />
    );
  }

  return (
    <KeepFocus epoch={epoch} composer={composer}>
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
              <LockReason value={search.lockReason}>
                {transcript()}
                {notices()}
                <SearchBox
                  search={search}
                  composer={composer}
                  words={words}
                  editable={turns.latestQuestion?.text}
                  hasConversation={hasConversation}
                  fillQuery={fillQuery}
                />
              </LockReason>
            </div>
          </div>
        </main>
        <SiteFooter hasSearch={hasConversation} hasHelp={false} />
      </div>
      {showHelp && (
        <SearchHelp
          clock={search.clock}
          access={accessInfo}
          hasSearch={hasConversation}
          returnToSearch={returnToSearch}
        />
      )}
    </KeepFocus>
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
