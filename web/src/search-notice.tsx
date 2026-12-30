import type { ReactNode } from "react";

import { CopyText } from "./copy-text";
import {
  getMessages,
  getSiteAddress,
  joinSentences,
  localize,
  useMessages,
} from "./locale";
import { besideSearch, OutsideLink } from "./new-tab";
import { saysInAccess } from "./search/sending";
import type { SearchSession } from "./search/session";
import type { useSearchFocus } from "./search-focus";
import { RetryCountdown, useRetryCountdown } from "./search-progress";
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

function noticeText({ notice, checkingReply }: SearchSession) {
  const m = getMessages();
  if (checkingReply) return m.reconnectHint;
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

export function SearchNotice(props: NoticeProps) {
  const m = useMessages();
  const { search } = props;
  const { line } = props.focus;
  const { notice, deletionWarning, sending } = search;
  const warning = deletionWarning ? m.resetUnconfirmed : "";
  const text = joinSentences(warning, noticeText(search), unsentText(search));
  const isError = !!warning || sending === "withdraw";
  const tone = notice?.tone ?? (isError ? "error" : "info");
  return (
    <div className={text ? `state-notice ${tone}` : "sr-only"}>
      <p role="alert" ref={line} tabIndex={-1}>
        {text}
      </p>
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
        <button
          className="pill"
          onClick={search.checkReply}
          disabled={search.checkingReply}
        >
          {m.checkReply}
        </button>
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

function NoticeActions(
  props: NoticeProps & { notice: NonNullable<SearchSession["notice"]> },
) {
  const { notice, search } = props;
  const { retry } = props.focus;
  const m = useMessages();
  const until = notice.retry?.until;
  const alternatives = notice.retry?.alternatives;
  const left = useRetryCountdown(until);
  const waiting = left > 0;
  return (
    <>
      {until != null && <RetryCountdown left={left} />}
      <div className="notice-actions">
        {notice.resume && (
          <button className="pill" ref={retry} onClick={search.retry}>
            {m.retryReload}
          </button>
        )}
        {notice.retry && (
          <button
            className="pill"
            ref={retry}
            onClick={search.retry}
            disabled={search.sending !== "now" || waiting}
          >
            {m.retrySearch}
          </button>
        )}
        {notice.reset && <ResetActions {...props} />}
        {alternatives && (
          <>
            {alternatives.question && (
              <CopyText
                text={alternatives.question}
                label={m.copyQuestion}
                labelByHand={m.copyQuestionByHand}
              />
            )}
            <OutsideLink className="pill" href={getSiteAddress()}>
              {m.openSourceCatalog}
            </OutsideLink>
          </>
        )}
      </div>
    </>
  );
}
