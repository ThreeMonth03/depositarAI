import type { CSSProperties, RefObject } from "react";
import { useId, useLayoutEffect, useRef, useState } from "react";

import type { Card, OverviewSentence } from "./api/endpoints";
import { safeDatasetUrl } from "./api/endpoints";
import { matchingHeadings } from "./csv-preview-text";
import { Caret } from "./foldout-label";
import type { CsvResourceContext } from "./generated/public-types";
import { citationStart } from "./graphemes";
import { localize, useLocale, useMessages } from "./locale";
import { isPlainClick } from "./plain-click";
import { cardAnchor, ResourceLanding } from "./result-cards";
import type { OverviewView } from "./search/messages";
import { isWeakMatch, type ResultSections } from "./search/result-sections";
import { overviewAnchor } from "./search/turn-views";
import { AnswerFeedback } from "./search-feedback";
import {
  RetryAnnouncement,
  StopWaiting,
  useRetryCountdown,
} from "./search-progress";
import { hasBox } from "./summary-space";

function matchingFiles(cards: Card[], { primary, relevant }: ResultSections) {
  const files = new Map<string, CsvResourceContext>();
  for (const index of primary) {
    if (isWeakMatch(index, relevant)) continue;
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
      {stop ? `${m.overviewWaiting} ` : m.overviewLoading}
      {stop && <StopWaiting stop={stop} />}
    </p>
  );
}

/** What a screen reader hears. It names the first wait and doesn't count. */
function statusText(overview: OverviewView, m: ReturnType<typeof useMessages>) {
  if (overview.state === "loading" && overview.stop) return m.overviewBusy;
  if (overview.state === "loading" && overview.manual)
    return overview.manual === "retry" ? m.overviewRetrying : m.overviewLoading;
  if (overview.state === "ready") return m.overviewReady;
  if (overview.state === "failed") return localize(overview.message, m);
  if (overview.state === "none") return m.overviewUnavailable;
  return "";
}

/** How many sentences fit into the closed summary, and the lines they take. */
function wholeSentences(text: HTMLElement) {
  const style = getComputedStyle(text);
  const line = parseFloat(style.lineHeight);
  const room = Number(style.getPropertyValue("--overview-lines"));
  const { top } = text.getBoundingClientRect();
  const ends = [...text.children].map((sentence) =>
    Math.ceil((sentence.getBoundingClientRect().bottom - top) / line),
  );
  // The first one stands there as a whole, however long it is.
  const count = Math.max(1, ends.filter((end) => end <= room).length);
  return { count, lines: ends[count - 1] };
}

/** End a closed summary with a sentence, and not in the middle of one. */
function useOverviewPreview(overview: OverviewView) {
  const summary = useRef<HTMLParagraphElement>(null);
  const [expanded, setExpanded] = useState(false);
  const [preview, setPreview] = useState<ReturnType<typeof wholeSentences>>();
  const sentences = overview.state === "ready" ? overview.sentences : undefined;
  useLayoutEffect(() => {
    const text = summary.current;
    if (!text || !sentences) return undefined;
    const measure = () => {
      // An earlier list that is closed has no lines.
      if (!text.clientHeight) return;
      const next = wholeSentences(text);
      setPreview((last) =>
        last?.count === next.count && last.lines === next.lines ? last : next,
      );
    };
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(text);
    return () => {
      observer.disconnect();
    };
  }, [sentences]);
  const canExpand =
    !!sentences && !!preview && preview.count < sentences.length;
  return {
    summary,
    expanded,
    setExpanded,
    canExpand,
    closed: canExpand && !expanded ? preview : undefined,
  };
}

function failureText(
  { message, waiting }: Extract<OverviewView, { state: "failed" }>,
  left: number,
) {
  return waiting ? waiting(left) : message;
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
  const reason = useId();
  return (
    <p className="overview-status">
      <span id={reason}>
        {failed && localize(failureText(overview, left), m)}
      </span>{" "}
      {onRetry && (
        <button
          className="pill overview-retry"
          type="button"
          disabled={left > 0}
          aria-describedby={left > 0 ? reason : undefined}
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
      onClick={(event) => {
        if (!isPlainClick(event)) return;
        const { hash, id } = event.currentTarget;
        onRevealCard(hash.slice(1), sentence, id);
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
  closed,
  onHiddenSource,
  ...sources
}: SummaryProps & {
  overview: Extract<OverviewView, { state: "ready" }>;
  text: RefObject<HTMLParagraphElement | null>;
  closed?: { count: number; lines: number };
  onHiddenSource: () => void;
}) {
  const pageLocale = useLocale();
  return (
    <p
      className={closed ? "overview-text short-text" : "overview-text"}
      ref={text}
      style={closed && ({ "--lines": closed.lines } as CSSProperties)}
      onFocus={({ target }) => {
        // A source link after the last shown sentence opens the summary.
        if (target.closest(".folded")) onHiddenSource();
      }}
    >
      {overview.sentences.map((sentence, index) => {
        const words = sentence.text.trimEnd();
        const start = citationStart(words);
        return (
          <span
            key={index}
            lang={overview.locale}
            className={closed && index >= closed.count ? "folded" : undefined}
          >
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
          className="pill"
          aria-controls={bodyId}
          aria-expanded={expanded}
          onClick={() => {
            setExpanded(!expanded);
          }}
        >
          {expanded ? m.overviewCollapse : m.overviewExpand}
          <Caret />
        </button>
      )}
      {(expanded || !canExpand) && <AnswerFeedback asks={false} />}
    </div>
  );
}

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
  const { summary, expanded, setExpanded, canExpand, closed } =
    useOverviewPreview(overview);
  const boxed = reserved || hasBox(overview);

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
          {ready && <span className="overview-note">{m.overviewWarning}</span>}
        </div>
        <div
          id={bodyId}
          className="overview-preview"
          data-loading={overview.state === "loading"}
        >
          {overview.state === "ready" ? (
            <SummaryText
              {...sources}
              overview={overview}
              text={summary}
              closed={closed}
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
