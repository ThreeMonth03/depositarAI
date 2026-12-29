import type { RefObject } from "react";
import { useId, useRef, useState } from "react";

import type { Card, OverviewSentence } from "./api/endpoints";
import { safeDatasetUrl } from "./api/endpoints";
import { useClipped } from "./clipped";
import { matchingHeadings } from "./csv-preview-text";
import type { CsvResourceContext } from "./generated/public-types";
import { citationStart } from "./graphemes";
import { localize, useLocale, useMessages } from "./locale";
import { cardAnchor, ResourceLanding } from "./result-cards";
import type { OverviewView } from "./search/messages";
import type { ResultSections } from "./search/result-sections";
import { overviewAnchor } from "./search/turn-views";
import { AnswerFeedback } from "./search-feedback";
import {
  BusyNotice,
  RetryAnnouncement,
  useRetryCountdown,
} from "./search-progress";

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
            {matchingHeadings(file, m)?.join(m.listSeparator)}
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
  if (overview.state === "none") return m.overviewUnavailable;
  return "";
}

function useOverviewPreview(ready: boolean) {
  const summary = useRef<HTMLParagraphElement>(null);
  const [expanded, setExpanded] = useState(false);
  const clipped = useClipped(summary, ready && !expanded);
  return {
    summary,
    expanded,
    setExpanded,
    canExpand: ready && (expanded || clipped),
  };
}

/** What stands in place of the summary: an offer, or why there is none. */
function SummaryOffer({
  overview,
  onRetry,
  announce,
}: {
  overview: Extract<OverviewView, { state: "offered" | "failed" }>;
  onRetry?: () => void;
  announce: boolean;
}) {
  const m = useMessages();
  const failed = overview.state === "failed";
  const until = failed ? overview.until : null;
  const left = useRetryCountdown(until);
  return (
    <p className="overview-status">
      {failed && localize(overview.message, m)}{" "}
      {onRetry && (
        <button
          className="text-action overview-retry"
          type="button"
          disabled={left > 0}
          onClick={onRetry}
        >
          {failed ? m.overviewRetry : m.overviewRequest}
        </button>
      )}
      {onRetry && announce && until != null && (
        <RetryAnnouncement left={left} message={m.overviewRetryNow} />
      )}
    </p>
  );
}

export type RevealCard = (
  id: string,
  sentence: OverviewSentence,
  citation: string,
) => void;

type SummaryProps = {
  cards: Card[];
  anchor: string;
  onRevealCard: RevealCard;
};

function Citation({
  sentence,
  index,
  rank,
  cards,
  anchor,
  onRevealCard,
}: SummaryProps & {
  sentence: OverviewSentence;
  index: number;
  rank: number;
}) {
  const m = useMessages();
  const detail = sentence.resource_id && m.checkedDetail;
  return (
    <a
      className="text-action overview-cite"
      id={["cite", anchor, index, rank].join("-")}
      href={`#${cardAnchor(anchor, rank)}`}
      title={detail}
      aria-label={
        m.overviewSource(rank, cards[rank - 1]?.title ?? "") +
        (detail ? `. ${detail}` : "")
      }
      onClick={({ currentTarget, ctrlKey, metaKey, shiftKey, altKey }) => {
        if (ctrlKey || metaKey || shiftKey || altKey) return;
        onRevealCard(currentTarget.hash.slice(1), sentence, currentTarget.id);
      }}
    >
      [{rank}]
    </a>
  );
}

// Model text is rendered as text; citations come only from checked sources.
function SummaryText({
  overview,
  text,
  onHiddenSource,
  ...sources
}: SummaryProps & {
  overview: Extract<OverviewView, { state: "ready" }>;
  text: RefObject<HTMLParagraphElement | null>;
  onHiddenSource: () => void;
}) {
  const pageLocale = useLocale();
  return (
    <p
      className="overview-text"
      ref={text}
      onFocus={({ target, currentTarget }) => {
        // A source link after the last shown line opens the summary.
        const end = currentTarget.getBoundingClientRect().bottom;
        if (target.getBoundingClientRect().top >= end) onHiddenSource();
      }}
    >
      {overview.sentences.map((sentence, index) => {
        const words = sentence.text.trimEnd();
        const start = citationStart(words);
        return (
          <span key={index} lang={overview.locale}>
            {words.slice(0, start)}
            <span className="overview-citation-tail">
              {words.slice(start)}
              <span className="overview-citations" lang={pageLocale}>
                {sentence.sources.map((rank) => (
                  <Citation
                    key={rank}
                    {...{ sentence, index, rank }}
                    {...sources}
                  />
                ))}
              </span>
            </span>{" "}
          </span>
        );
      })}
    </p>
  );
}

function SummaryFooter({
  bodyId,
  canExpand,
  expanded,
  setExpanded,
}: {
  bodyId: string;
  canExpand: boolean;
  expanded: boolean;
  setExpanded: (expanded: boolean) => void;
}) {
  const m = useMessages();
  return (
    <div className="overview-footer">
      {canExpand && (
        <button
          type="button"
          className="text-action overview-toggle"
          aria-controls={bodyId}
          aria-expanded={expanded}
          onClick={() => {
            setExpanded(!expanded);
          }}
        >
          {expanded ? m.overviewCollapse : m.overviewExpand}
          <span className="disclosure-caret" aria-hidden="true">
            ▾
          </span>
        </button>
      )}
      <AnswerFeedback asks={false} />
    </div>
  );
}

const hasBox = (state: OverviewView["state"], reserved: boolean) =>
  reserved || state === "ready" || state === "loading";

/** Everything but a finished summary. */
function SummaryLine({
  overview,
  announce,
  onRetry,
}: {
  overview: Exclude<OverviewView, { state: "ready" }>;
  announce: boolean;
  onRetry?: () => void;
}) {
  const m = useMessages();
  if (overview.state === "loading") return <Loading stop={overview.stop} />;
  if (overview.state === "none")
    return <p className="overview-status">{m.overviewUnavailable}</p>;
  return (
    <SummaryOffer
      key={overview.state === "failed" ? overview.until : undefined}
      {...{ overview, announce, onRetry }}
    />
  );
}

export function OverviewPanel({
  overview,
  onRetry,
  announce,
  reserved,
  ...sources
}: SummaryProps & {
  overview: OverviewView;
  onRetry?: () => void;
  announce: boolean;
  reserved: boolean;
}) {
  const m = useMessages();
  const bodyId = useId();
  const heading = useRef<HTMLHeadingElement>(null);
  const ready = overview.state === "ready";
  const { summary, expanded, setExpanded, canExpand } =
    useOverviewPreview(ready);
  const boxed = hasBox(overview.state, reserved);

  return (
    <>
      <p className="sr-only" aria-live="polite" aria-atomic="true">
        {announce && statusText(overview, m)}
      </p>
      <section
        className={boxed ? "overview" : "overview-line"}
        data-reserved={reserved}
        hidden={!boxed && overview.state === "none"}
        aria-label={m.overview}
      >
        <div className="overview-header">
          <h3
            id={overviewAnchor(sources.anchor)}
            className="overview-title"
            tabIndex={-1}
            ref={heading}
          >
            {m.overview}
          </h3>
          <span className="overview-note">{m.overviewWarning}</span>
        </div>
        <div
          id={bodyId}
          className="overview-preview"
          data-expanded={expanded}
          data-loading={overview.state === "loading"}
        >
          {overview.state === "ready" ? (
            <SummaryText
              {...sources}
              overview={overview}
              text={summary}
              onHiddenSource={() => {
                setExpanded(true);
              }}
            />
          ) : (
            <SummaryLine
              overview={overview}
              announce={announce}
              onRetry={
                onRetry &&
                (() => {
                  heading.current?.focus();
                  onRetry();
                })
              }
            />
          )}
        </div>
        {ready && (
          <SummaryFooter {...{ bodyId, canExpand, expanded, setExpanded }} />
        )}
      </section>
    </>
  );
}
