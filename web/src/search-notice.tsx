import type { ReactNode, RefObject } from "react";

import { CopyText } from "./copy-text";
import { getSiteAddress, localize, useMessages } from "./locale";
import { OutsideLink } from "./outside-link";
import type { SearchSession } from "./search/session";
import { RetryCountdown, useRetryCountdown } from "./search-progress";
import { besideSearch } from "./site-chrome";

type NoticeProps = {
  notice: SearchSession["notice"];
  catalogFile: boolean;
  canKeepText: boolean;
  resetButton?: ReactNode;
  disabled: boolean;
  deletionWarning: boolean;
  checkingReply: boolean;
  checkReply: SearchSession["checkReply"];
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

export function SearchNotice(props: NoticeProps) {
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
  props: NoticeProps & { notice: NonNullable<SearchSession["notice"]> },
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
            <OutsideLink className="text-action" href={getSiteAddress()}>
              {m.openSourceCatalog}
            </OutsideLink>
          </>
        )}
      </div>
    </>
  );
}
