import type { ReactNode } from "react";

import { CopyText } from "./copy-text";
import { getSiteAddress, localize, useMessages } from "./locale";
import { OutsideLink } from "./outside-link";
import type { SearchSession } from "./search/session";
import type { useSearchFocus } from "./search-focus";
import { RetryCountdown, useRetryCountdown } from "./search-progress";
import { besideSearch } from "./site-chrome";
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

export function SearchNotice(props: NoticeProps) {
  const m = useMessages();
  const { notice, deletionWarning, checkingReply } = props.search;
  const message = checkingReply
    ? m.reconnectHint
    : notice && localize(notice.message, m);
  const text = [deletionWarning && m.resetUnconfirmed, message]
    .filter(Boolean)
    .join(" ");
  const tone = notice?.tone ?? "error";
  return (
    <div className={text ? `state-notice ${tone}` : "sr-only"}>
      <p role="alert">{text}</p>
      <BusyCatalogLink search={props.search} />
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
      {resetButton}
      {search.canKeepText && (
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
      )}
      {search.notice?.reset?.lookup && (
        <button
          className="pill"
          onClick={() => void search.checkReply()}
          disabled={search.checkingReply}
        >
          {m.checkReply}
        </button>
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
        {notice.reset && <ResetActions {...props} />}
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
            disabled={search.disabled || waiting}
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
            <OutsideLink className="text-action" href={getSiteAddress()}>
              {m.openSourceCatalog}
            </OutsideLink>
          </>
        )}
      </div>
    </>
  );
}
