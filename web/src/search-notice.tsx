import type { ReactNode } from "react";
import { useId } from "react";

import { CopyText } from "./copy-text";
import {
  getMessages,
  getSiteAddress,
  joinSentences,
  localize,
  sentenceAfter,
  useMessages,
} from "./locale";
import { besideSearch, OutsideLink } from "./new-tab";
import { reasons, saysInAccess } from "./search/sending";
import type { SearchSession } from "./search/session";
import { NoticeText } from "./search-access";
import { SearchButton } from "./search-button";
import type { useSearchFocus } from "./search-focus";
import {
  RetryCountdown,
  SpokenWait,
  useRetryCountdown,
} from "./search-progress";
import { siteFeaturesOf } from "./site-features";

type NoticeProps = {
  search: SearchSession;
  focus: ReturnType<typeof useSearchFocus>;
  resetButton?: ReactNode;
};

function BusyCatalogLink({ search }: { search: SearchSession }) {
  const m = useMessages();
  const { catalog_file } = siteFeaturesOf(search.access.info?.trace_policy);
  if (!catalog_file || search.checkingReply || !search.notice?.retry?.busy)
    return null;
  return (
    <p>
      <a className="text-action" href="/catalog" {...besideSearch(true)}>
        {m.busyCatalog}
      </a>
    </p>
  );
}

function noticeText({ notice, checkingReply, isOffline }: SearchSession) {
  const m = getMessages();
  if (checkingReply) return isOffline ? m.progressReconnect : m.reconnectHint;
  return notice ? localize(notice.message, m) : "";
}

/** What the page says about a question that the visitor sent too early. The
 * notice about the access has its own words for it.
 */
function unsentText(search: SearchSession) {
  const m = getMessages();
  const { pressed, sending, trace } = search;
  if (!pressed || pressed.goesOut || saysInAccess(search)) return "";
  if (trace.isWithdrawing)
    return joinSentences(m.traceDeleting, m.accessNotSent);
  if (sending === "withdraw")
    return joinSentences(m.traceWithdrawalUnconfirmed, m.accessNotSent);
  return sending === "running" ? "" : m.accessNotSent;
}

function NoticeLine({
  search,
  focus,
  said,
  unsent,
}: NoticeProps & { said: string; unsent: string }) {
  const { announced, notice, sending } = search;
  const { line } = focus;
  const until = notice?.retry?.until;
  // Beside an answer, Enter moves the focus to the line, and that reads it.
  const isFocused = sending === "choose";
  return (
    <p id={reasons.notice} ref={line} tabIndex={-1}>
      <span role="alert" key={announced}>
        <NoticeText said={said} added={isFocused ? "" : unsent} />
        {until != null && <SpokenWait said={said} until={until} key={until} />}
      </span>
      {isFocused && sentenceAfter(said, unsent)}
    </p>
  );
}

export function SearchNotice(props: NoticeProps) {
  const m = useMessages();
  const { search } = props;
  const { notice, deletionWarning, sending } = search;
  const warning = deletionWarning ? m.resetUnconfirmed : "";
  const said = joinSentences(warning, noticeText(search));
  const unsent = unsentText(search);
  const isError = !!warning || sending === "withdraw";
  const tone = notice?.tone ?? (isError ? "error" : "info");
  return (
    <div className={said || unsent ? `state-notice ${tone}` : "sr-only"}>
      <NoticeLine {...props} said={said} unsent={unsent} />
      <BusyCatalogLink search={search} />
      {notice && (
        <NoticeActions {...props} notice={notice} key={notice.retry?.until} />
      )}
    </div>
  );
}

function ResetActions({ search, focus, resetButton }: NoticeProps) {
  const { restart } = focus;
  const m = useMessages();
  return (
    <>
      {search.notice?.reset?.lookup && (
        <SearchButton
          className="pill"
          onClick={search.checkReply}
          disabled={search.checkingReply}
        >
          {m.checkReply}
        </SearchButton>
      )}
      {search.canKeepText ? (
        <button
          className="pill"
          ref={restart}
          onClick={() => {
            focus.expectReset();
            search.reset(true);
          }}
        >
          {m.restartKeepQuestion}
        </button>
      ) : (
        resetButton
      )}
    </>
  );
}

/** What the visitor can do while the site can't search. */
function Alternatives({ question }: { question?: string }) {
  const m = useMessages();
  return (
    <>
      {question && (
        <CopyText
          text={question}
          label={m.copyQuestion}
          labelByHand={m.copyQuestionByHand}
        />
      )}
      <OutsideLink className="pill" href={getSiteAddress()}>
        {m.openSourceCatalog}
      </OutsideLink>
    </>
  );
}

function NoticeActions(
  props: NoticeProps & { notice: NonNullable<SearchSession["notice"]> },
) {
  const { notice, search } = props;
  const { retry } = props.focus;
  const m = useMessages();
  const until = notice.retry?.until;
  const left = useRetryCountdown(until);
  const waiting = left > 0;
  const countdown = useId();
  return (
    <>
      {until != null && <RetryCountdown left={left} id={countdown} />}
      <div className="notice-actions">
        {notice.resume && (
          <button className="pill" ref={retry} onClick={search.retry}>
            {m.retryReload}
          </button>
        )}
        {notice.retry && (
          <SearchButton
            className="pill"
            ref={retry}
            onClick={search.retry}
            disabled={search.sending !== "now" || waiting}
            {...(waiting && { "aria-describedby": countdown })}
          >
            {m.retrySearch}
          </SearchButton>
        )}
        {notice.reset && <ResetActions {...props} />}
        {notice.retry?.alternatives && (
          <Alternatives {...notice.retry.alternatives} />
        )}
      </div>
    </>
  );
}
