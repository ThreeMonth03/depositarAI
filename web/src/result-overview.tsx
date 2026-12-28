import { useEffect, useId, useRef, useState } from "react";

import type { Card, OverviewSentence } from "./api/endpoints";
import { safeDatasetUrl } from "./api/endpoints";
import { CopyText } from "./copy-link";
import type { CsvResourceContext } from "./generated/public-types";
import { citationStart } from "./graphemes";
import { localize, useLocale, useMessages } from "./locale";
import { cardAnchor, ResourceLanding } from "./result-cards";
import { summaryText } from "./search/export";
import type { OverviewView } from "./search/messages";
import type { ResultSections } from "./search/result-sections";
import { overviewAnchor } from "./search/turn-views";
import { AnswerFeedback } from "./search-feedback";
import { BusyNotice, useRetryCountdown } from "./search-progress";

function matchingFiles(cards: Card[], { primary, relevant }: ResultSections) {
  const files = new Map<string, CsvResourceContext>();
  for (const index of primary) {
    if (relevant !== null && index >= relevant) continue;
    for (const file of cards[index].resource_context) {
      if (file.format !== "CSV" || !file.matching_columns) continue;
      if (files.has(file.url) || !safeDatasetUrl(file.url)) continue;
      files.set(file.url, file);
      if (files.size === 3) return [...files.values()];
    }
  }
  return [...files.values()];
}

export function WhereToLook({
  cards,
  sections,
}: {
  cards: Card[];
  sections: ResultSections;
}) {
  const m = useMessages();
  const files = matchingFiles(cards, sections);
  if (!files.length) return null;
  return (
    <section className="overview" aria-label={m.whereToLook}>
      <h3 className="overview-title">{m.whereToLook}</h3>
      <div className="resource-contexts">
        {files.map((file) => (
          <div className="resource-context" key={file.url}>
            <ResourceLanding resource={file} />{" "}
            {file.matching_columns
              ?.map((index) => {
                const name = file.columns[index];
                const layout = file.csv_layout;
                return layout?.certain
                  ? m.columnPosition(name, layout.positions[index])
                  : name;
              })
              .join(m.listSeparator)}
          </div>
        ))}
      </div>
    </section>
  );
}

function Loading({ stop }: { stop?: () => void }) {
  const m = useMessages();
  return (
    <p className="overview-status">
      {stop ? <BusyNotice stop={stop} /> : m.overviewLoading}
    </p>
  );
}

function statusText(overview: OverviewView, m: ReturnType<typeof useMessages>) {
  if (overview.state === "loading" && overview.stop) return m.progressBusy;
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
  cards,
  onRetry,
}: {
  overview: OverviewView;
  cards: Card[];
  onRetry?: () => void;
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
        <AnswerFeedback />
        {overview.state === "ready" && (
          <CopyText
            text={summaryText(overview.sentences, cards)}
            label={m.copySummary}
            labelByHand={m.copySummaryByHand}
          />
        )}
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

export type RevealCard = (
  id: string,
  sentence: OverviewSentence,
  citation: string,
) => void;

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
  onRevealCard: RevealCard;
  announce: boolean;
  showNote: boolean;
}) {
  const m = useMessages();
  const pageLocale = useLocale();
  const bodyId = useId();
  const heading = useRef<HTMLHeadingElement>(null);
  const ready = overview.state === "ready";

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
        data-absent={overview.state === "failed" && !overview.retry}
      >
        {showNote && <p className="overview-note">{m.overviewNote}</p>}
        {overview.state === "loading" && <Loading stop={overview.stop} />}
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
                  <span key={index} lang={overview.locale}>
                    {text.slice(0, start)}
                    <span className="overview-citation-tail">
                      {text.slice(start)}
                      <span className="overview-citations" lang={pageLocale}>
                        {sentence.sources.map((rank) => (
                          <a
                            className="overview-cite"
                            key={rank}
                            id={["cite", anchor, index, rank].join("-")}
                            href={`#${cardAnchor(anchor, rank)}`}
                            title={sentence.resource_id && m.checkedDetail}
                            aria-label={
                              m.overviewSource(
                                rank,
                                cards[rank - 1]?.title ?? "",
                              ) +
                              (sentence.resource_id
                                ? `. ${m.checkedDetail}`
                                : "")
                            }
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
                                sentence,
                                currentTarget.id,
                              );
                            }}
                          >
                            {rank}
                          </a>
                        ))}
                      </span>
                    </span>{" "}
                  </span>
                );
              })}
            </p>
          </>
        )}
        <OverviewFooter
          cards={cards}
          key={overview.state === "failed" ? overview.until : undefined}
          overview={overview}
          onRetry={
            onRetry &&
            (() => {
              heading.current?.focus();
              onRetry();
            })
          }
        />
      </div>
    </section>
  );
}
