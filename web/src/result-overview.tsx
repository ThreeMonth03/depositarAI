import { Fragment, useEffect, useId, useRef, useState } from "react";

import type { Card, OverviewSentence } from "./api/endpoints";
import { citationStart } from "./graphemes";
import { localize, useMessages } from "./locale";
import { cardAnchor } from "./result-cards";
import type { OverviewView } from "./search/messages";
import { overviewAnchor } from "./search/turn-views";
import { AnswerFeedback } from "./search-feedback";
import { useRetryCountdown } from "./search-progress";

function statusText(overview: OverviewView, m: ReturnType<typeof useMessages>) {
  if (overview.state === "loading" && overview.manual)
    return overview.manual === "retry" ? m.overviewRetrying : m.overviewLoading;
  if (overview.state === "ready") return m.overviewReady;
  if (overview.state === "failed") return localize(overview.message, m);
  return "";
}

function useOverviewPreview(ready: boolean) {
  const summary = useRef<HTMLParagraphElement>(null);
  const [expanded, setExpanded] = useState(false);
  const [overflowing, setOverflowing] = useState(false);
  useEffect(() => {
    const shown = summary.current;
    if (!ready || expanded || !shown) return undefined;
    const observer = new ResizeObserver(() => {
      setOverflowing(shown.scrollHeight > shown.clientHeight);
    });
    observer.observe(shown);
    return () => {
      observer.disconnect();
    };
  }, [expanded, ready]);

  return {
    summary,
    expanded,
    setExpanded,
    canExpand: ready && (expanded || overflowing),
  };
}

function OverviewFooter({
  overview,
  onRetry,
  showNote,
}: {
  overview: OverviewView;
  onRetry?: () => void;
  showNote: boolean;
}) {
  const m = useMessages();
  const left = useRetryCountdown(
    overview.state === "failed" ? overview.until : null,
  );
  if (overview.state === "offered")
    return (
      <div className="overview-footer">
        {onRetry && (
          <button className="overview-retry" type="button" onClick={onRetry}>
            {m.overviewRequest}
          </button>
        )}
        <AnswerFeedback />
      </div>
    );
  if (overview.state !== "failed")
    return (
      <div className="overview-footer">
        {showNote && <p className="overview-note">{m.overviewNote}</p>}
        <AnswerFeedback />
      </div>
    );
  return (
    <p className="overview-status">
      {localize(overview.message, m)}
      {onRetry && (
        <>
          {" "}
          <button
            className="overview-retry"
            type="button"
            disabled={left > 0}
            onClick={onRetry}
          >
            {m.overviewRetry}
          </button>
        </>
      )}
    </p>
  );
}

// Model text is rendered as text; citations come only from checked sources.
export function OverviewPanel({
  overview,
  cards,
  anchor,
  onRetry,
  onRevealCard,
  announce,
  showNote,
}: {
  overview: OverviewView;
  cards: Card[];
  anchor: string;
  onRetry?: () => void;
  onRevealCard: (id: string, field: OverviewSentence["field"]) => void;
  announce: boolean;
  showNote: boolean;
}) {
  const m = useMessages();
  const bodyId = useId();
  const heading = useRef<HTMLHeadingElement>(null);
  const ready = overview.state === "ready";
  const absent = overview.state === "failed" && !overview.retry;

  const { summary, expanded, setExpanded, canExpand } =
    useOverviewPreview(ready);

  return (
    <section className="overview" aria-label={m.overview}>
      <div className="overview-header">
        <h3
          id={overviewAnchor(anchor)}
          className="overview-title"
          tabIndex={-1}
          ref={heading}
        >
          <span aria-hidden="true">✦</span> {m.overview}
        </h3>
        {canExpand && (
          <button
            type="button"
            className="text-button overview-toggle"
            aria-controls={bodyId}
            aria-expanded={expanded}
            onClick={() => {
              setExpanded(!expanded);
            }}
          >
            {expanded ? m.overviewCollapse : m.overviewExpand}
          </button>
        )}
      </div>
      <p className="sr-only" aria-live="polite" aria-atomic="true">
        {announce && statusText(overview, m)}
      </p>
      <div
        id={bodyId}
        className="overview-preview"
        data-expanded={expanded}
        data-absent={absent}
      >
        {overview.state === "loading" && (
          <p className="overview-status">{m.overviewLoading}</p>
        )}
        {overview.state === "ready" && (
          <>
            <p
              className="overview-text"
              ref={summary}
              onFocus={({ target, currentTarget }) => {
                // A source link after the last shown line opens the summary.
                const end = currentTarget.getBoundingClientRect().bottom;
                if (target.getBoundingClientRect().top >= end)
                  setExpanded(true);
              }}
            >
              {overview.sentences.map((sentence, index) => {
                const text = sentence.text.trimEnd();
                const start = citationStart(text);
                return (
                  <Fragment key={index}>
                    {text.slice(0, start)}
                    <span className="overview-citation-tail">
                      {text.slice(start)}
                      <span className="overview-citations">
                        {sentence.sources.map((rank) => (
                          <a
                            className="overview-cite"
                            key={rank}
                            href={`#${cardAnchor(anchor, rank)}`}
                            aria-label={m.overviewSource(
                              rank,
                              cards[rank - 1]?.title ?? "",
                            )}
                            onClick={({
                              currentTarget,
                              ctrlKey,
                              metaKey,
                              shiftKey,
                              altKey,
                            }) => {
                              if (ctrlKey || metaKey || shiftKey || altKey)
                                return;
                              onRevealCard(
                                currentTarget.hash.slice(1),
                                sentence.field,
                              );
                            }}
                          >
                            {rank}
                          </a>
                        ))}
                      </span>
                    </span>{" "}
                  </Fragment>
                );
              })}
            </p>
          </>
        )}
        <OverviewFooter
          key={overview.state === "failed" ? overview.until : undefined}
          overview={overview}
          onRetry={
            onRetry &&
            (() => {
              heading.current?.focus();
              onRetry();
            })
          }
          showNote={showNote}
        />
      </div>
    </section>
  );
}
