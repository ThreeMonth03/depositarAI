import type { ReactNode } from "react";
import {
  createContext,
  Fragment,
  useContext,
  useEffect,
  useId,
  useRef,
  useState,
} from "react";

import type {
  Card,
  OverviewSentence,
  ReportInteraction,
  ResourceLink,
} from "./api/endpoints";
import { safeDatasetUrl, safePublisherUrl } from "./api/endpoints";
import {
  cardArea,
  datasetName,
  datasetTitle,
  fileTitle,
  fittingFiles,
  formatMatch,
  hasFittingColumn,
  lacksFiles,
  licenceText,
  noteText,
  quotedFiles,
} from "./card-facts";
import { matchingHeadings } from "./csv-preview-text";
import { FindableGroup } from "./findable-group";
import { Caret } from "./foldout-label";
import type { PublicFilterExample } from "./generated/public-types";
import type { TopicHighlighter } from "./highlight-topic";
import { useMessages } from "./locale";
import type { Messages } from "./locale-zh-tw";
import { OutsideLink } from "./new-tab";
import type { AppliedConditions } from "./result-conditions";
import {
  coverageLabel,
  gapSentence,
  unknownFields,
  yearsInFilter,
} from "./result-conditions";
import { keepInPlace } from "./search-position";

type SourceField = OverviewSentence["field"];
type CitedSource = Pick<OverviewSentence, "field" | "resource_id">;
const noSource: CitedSource = {};
const Source = createContext(noSource);

/** The citation that led to this card. Each visit has an object of its own. */
export const useCitation = () => useContext(Source);

/** Mark the fact that a sentence of the summary comes from. */
export function useSourceField(
  field: SourceField,
  ...resourceIds: (string | undefined)[]
) {
  const selected = useContext(Source);
  const m = useMessages();
  return field &&
    selected.field === field &&
    (!selected.resource_id || resourceIds.includes(selected.resource_id))
    ? {
        "data-source-field": field,
        "aria-description": m.sourceField[field],
      }
    : undefined;
}

// A break after an underscore keeps the file name intact when copied.
function breakable(name: string) {
  return name.split(/(?<=_)(?=[\p{L}\p{N}])/u).map((part, index) => (
    <Fragment key={index}>
      {index > 0 && <wbr />}
      {part}
    </Fragment>
  ));
}

/** Open a page of the catalog in a new tab. A middle click counts as well. */
function CatalogLink({
  href,
  className,
  onOpen,
  children,
}: {
  href: string;
  className?: string;
  onOpen?: () => void;
  children: ReactNode;
}) {
  return (
    <a
      href={href}
      className={className}
      target="_blank"
      rel="noopener noreferrer"
      onClick={onOpen}
      onAuxClick={(event) => {
        if (event.button === 1) onOpen?.();
      }}
    >
      {children}
      <span aria-hidden="true">↗</span>
    </a>
  );
}

export function ResourceLanding({
  resource,
  source,
  onOpen,
}: {
  resource: ResourceLink;
  source?: ReturnType<typeof useSourceField>;
  onOpen?: () => void;
}) {
  const m = useMessages();
  const href = safeDatasetUrl(resource.url);
  const name = (
    <span {...(resource.name.trim() && source)}>
      {breakable(fileTitle(resource.name, href, m))}
    </span>
  );
  if (!href) return name;
  return (
    <CatalogLink className="text-action" href={href} onOpen={onOpen}>
      {name}
      {"\u00a0"}
    </CatalogLink>
  );
}

export function cardAnchor(anchor: string, rank: number): string {
  return `result-${anchor}-${String(rank)}`;
}

type Fact = {
  text?: string;
  source?: "publisher" | "period" | "place" | "format";
  className?: string;
};

function CardFact({ text, source, className }: Fact) {
  const mark = useSourceField(source);
  return (
    <span className={className} {...mark}>
      {text}
    </span>
  );
}

function publisherFact(card: Card, m: Messages): Fact {
  return card.organization_title
    ? { text: card.organization_title, source: "publisher" }
    : { text: m.siteName };
}

function licenceFact({ licence }: Card, m: Messages): Fact {
  // A reply that an older site stored doesn't say whether there is one.
  if (licence === undefined) return {};
  return { text: licence ? licenceText(licence, m) : m.noLicence };
}

function filesFact(card: Card, m: Messages): Fact {
  const className = "card-whole";
  const { file_count: count } = card;
  const formats = card.resource_formats.join(m.listSeparator);
  // Without a file to open, the number would mislead.
  const files =
    count === undefined || lacksFiles(card) ? "" : m.fileCount(count);
  if (!formats) return { text: files, className };
  const text = files ? m.withNote(files, formats) : formats;
  return { text, source: "format", className };
}

function periodFact(card: Card, applied: AppliedConditions, m: Messages): Fact {
  const relation = applied?.time && card.time_relation;
  const note = relation ? m.timeRelation[relation] : undefined;
  return {
    text: coverageLabel(card.temporal_coverage, note),
    source: "period",
    className: "card-whole",
  };
}

function areaFact(card: Card, m: Messages): Fact {
  const area = cardArea(card, m);
  const text = area?.relation
    ? m.withNote(area.short, area.relation)
    : area?.short;
  return { text, source: "place" };
}

/** Who publishes the dataset, and what a visitor chooses it by. */
function CardFacts({
  card,
  applied,
}: {
  card: Card;
  applied: AppliedConditions;
}) {
  const m = useMessages();
  const facts = [
    publisherFact(card, m),
    licenceFact(card, m),
    filesFact(card, m),
    periodFact(card, applied, m),
    areaFact(card, m),
  ].filter(({ text }) => text);
  return (
    <p className="card-facts">
      {facts.map((fact, index) => (
        <Fragment key={index}>
          {index > 0 && "\u00a0· "}
          <CardFact {...fact} />
        </Fragment>
      ))}
    </p>
  );
}

/** What the table of conditions says about a dataset, such as "not public". */
function CardNotes({ card }: { card: Card }) {
  const m = useMessages();
  return card.notes?.map((note) => {
    const { condition, value, url } = note;
    const text = noteText(note, m);
    const href = url && safePublisherUrl(url);
    return (
      text && (
        <p className="card-note" key={`${condition} ${value}`}>
          {text}
          {href && (
            <>
              {" "}
              <OutsideLink
                className="text-action"
                href={href}
                aria-label={m.publisherPageOf(card.organization_title)}
              >
                {m.publisherPage}
              </OutsideLink>
            </>
          )}
        </p>
      )
    );
  });
}

type DatasetTitle = Pick<
  Card | PublicFilterExample,
  "url" | "title" | "language" | "inferred_language"
>;

/**
 * A title and its description can be in different languages. Check the
 * letters of each passage against the languages of the data.
 */
export function textLanguage(
  { language, inferred_language }: DatasetTitle,
  text: string,
) {
  const languages = language?.length ? language : [inferred_language];
  const letters = text.replace(/\P{L}/gu, "");
  if (/^\p{Script=Latin}+$/u.test(letters))
    return languages.every((code) => code === "eng") ? "en" : undefined;
  // Japanese and Korean titles can also have only Chinese characters.
  const isChinese =
    /\p{Script=Han}/u.test(letters) &&
    /^[\p{Script=Han}\p{Script=Latin}]+$/u.test(letters);
  return isChinese &&
    languages.includes("zho") &&
    languages.every((code) => code === "zho" || code === "eng")
    ? "zh-Hant-TW"
    : undefined;
}

function MarkedText({
  text,
  span,
}: {
  text: string;
  span: ReturnType<TopicHighlighter> | undefined;
}) {
  if (!span) return <>{text}</>;
  return (
    <>
      {text.slice(0, span.start)}
      <mark>{text.slice(span.start, span.end)}</mark>
      {text.slice(span.end)}
    </>
  );
}

function CardTitle({
  card,
  url,
  matchTopic,
}: {
  card: DatasetTitle;
  url?: string;
  matchTopic?: TopicHighlighter;
}) {
  const m = useMessages();
  const title = card.title.trim();
  const source = useSourceField("title");
  return title ? (
    <span lang={textLanguage(card, title)} {...source}>
      <MarkedText text={title} span={matchTopic?.(title)} />
    </span>
  ) : (
    datasetTitle(card.title, url, m)
  );
}

export function DatasetLink({
  card,
  matchTopic,
  onOpen,
}: {
  card: DatasetTitle;
  matchTopic?: TopicHighlighter;
  onOpen?: () => void;
}) {
  const url = safeDatasetUrl(card.url);
  if (!url) return <CardTitle {...{ card, matchTopic }} />;
  return (
    <CatalogLink href={url} onOpen={onOpen}>
      <CardTitle {...{ card, matchTopic, url }} />
    </CatalogLink>
  );
}

export function reportDatasetOpen(
  report: ReportInteraction | undefined,
  card: Card,
  rank: number,
) {
  const dataset_id = card.dataset_id;
  void report?.({ action: "result_click", dataset_id, rank }).catch(() => {});
}

// The clamp hides lines without removing their text. A match can cross
// the text nodes on either side of the previous mark after a resize.
function visibleMatch(
  excerpt: HTMLElement,
  bottom: number,
  start: number,
  end: number,
) {
  const range = document.createRange();
  const nodes = document.createTreeWalker(excerpt, NodeFilter.SHOW_TEXT);
  let offset = 0;
  for (let node = nodes.nextNode(); node; node = nodes.nextNode()) {
    const next = offset + (node.textContent ?? "").length;
    if (start >= offset && start < next) range.setStart(node, start - offset);
    if (end <= next) {
      range.setEnd(node, end - offset);
      const box = range.getBoundingClientRect();
      return box.height > 0 && box.bottom <= bottom;
    }
    offset = next;
  }
  return false;
}

/** Mark a match that the visitor can see. A cut text hides its later lines. */
function useVisibleMatch(
  text: string,
  matchTopic: TopicHighlighter,
  cut: boolean,
) {
  const box = useRef<HTMLDivElement>(null);
  const passage = useRef<HTMLParagraphElement>(null);
  const [preview, setPreview] = useState(() => matchTopic(text));
  useEffect(() => {
    const outer = box.current;
    const element = passage.current;
    if (!outer || !element || !cut) return undefined;
    const measure = () => {
      // A folded list has no visible lines to measure. The observer
      // measures them when the list opens.
      if ("checkVisibility" in element && !element.checkVisibility()) return;
      const { bottom } = outer.getBoundingClientRect();
      setPreview(
        matchTopic(text, ({ start, end }) =>
          visibleMatch(element, bottom, start, end),
        ),
      );
    };
    const observer = new ResizeObserver(measure);
    observer.observe(outer);
    document.fonts.addEventListener("loadingdone", measure);
    return () => {
      observer.disconnect();
      document.fonts.removeEventListener("loadingdone", measure);
    };
  }, [text, cut, matchTopic]);
  return { box, passage, span: cut ? preview : matchTopic(text) };
}

/** What the catalog has when a description is missing or repeats the title. */
function otherTexts({ presentation = {} }: Card, m: Messages, file?: string) {
  const { summary, file_descriptions: files } = presentation;
  return [
    ...(summary && summary.source !== "process_step"
      ? [
          {
            from:
              file === undefined
                ? m.summarySources[summary.source]
                : m.quotedFrom(fileTitle(file, undefined, m)),
            text: summary.text,
          },
        ]
      : []),
    ...(files ?? []).map(({ name, text }) => ({
      from: m.fromFile(name),
      text,
    })),
  ];
}

/** What the publisher wrote, or what the catalog has in its place. */
function CardText({
  card,
  matchTopic,
  whole,
}: {
  card: Card;
  matchTopic: TopicHighlighter;
  whole: boolean;
}) {
  const m = useMessages();
  const source = useSourceField("description");
  const { snippet, presentation } = card;
  const { box, passage, span } = useVisibleMatch(snippet, matchTopic, !whole);
  const quoted = quotedFiles(card);
  const quote = useSourceField("excerpt", ...quoted.map((f) => f.resource_id));
  const others = otherTexts(card, m, quoted.at(0)?.name);
  const names = presentation?.file_names;
  if (!snippet && !others.length && !names) return null;
  return (
    <div className={whole ? "card-text" : "card-text clamped"} ref={box}>
      {others.map(({ from, text }) => (
        <p key={from} {...(quoted.length > 0 && quote)}>
          <span className="summary-source">{from}</span>
          <span lang={textLanguage(card, text)}>{text}</span>
        </p>
      ))}
      {names && (
        <p>
          <span className="summary-source">{m.namesOfFiles}</span>
          <span>{names.join(m.listSeparator)}</span>
        </p>
      )}
      {snippet && (
        <p
          className="excerpt"
          ref={passage}
          lang={textLanguage(card, snippet)}
          {...source}
        >
          <MarkedText text={snippet} span={span} />
        </p>
      )}
    </div>
  );
}

/** Say in one line for each condition why nobody can tell whether it fits. */
function Unconfirmed({
  card,
  applied,
}: {
  card: Card;
  applied: AppliedConditions;
}) {
  const m = useMessages();
  const fields = unknownFields(card);
  const reasons = fields.map((field) => gapSentence(card, field, applied));
  if (!reasons.length && card.condition_status === "unknown")
    reasons.push(m.incompleteMetadata);
  const years = yearsInFilter(card, applied);
  const undated = card.temporal_coverage.status === "absent";
  if (undated && years.length && fields.includes("time"))
    reasons.push(m.namesMention(years.join(m.listSeparator)));
  return reasons.map((reason) => (
    <p className="card-note unknown" key={reason}>
      {m.sentenceEnd(reason)}
    </p>
  ));
}

/** The files and columns that a visitor asked for. */
function FittingFiles({ card, onOpen }: { card: Card; onOpen: () => void }) {
  const m = useMessages();
  return fittingFiles(card).map((file) => {
    const columns = hasFittingColumn(file) && matchingHeadings(file, m);
    return (
      <p className="card-note fitting-file" key={file.url}>
        {m.fittingFile}
        <ResourceLanding resource={file} onOpen={onOpen} />
        {columns && (
          <span className="matching-columns">{m.fittingColumns(columns)}</span>
        )}
      </p>
    );
  });
}

/** Say why a file has the chosen format although the catalog differs. */
function FormatNote({ card }: { card: Card }) {
  const m = useMessages();
  const match = formatMatch(card, m);
  if (!match) return null;
  return (
    <p className="format-match" title={`${match.name} · ${match.text}`}>
      <span>{match.name}</span> · {match.text}
    </p>
  );
}

export function ResultCard({
  card,
  matchTopic,
  rank,
  id,
  applied,
  report,
  duplicates,
  heading: Heading,
  summaryHref,
  source = noSource,
  children,
}: {
  card: Card;
  matchTopic: TopicHighlighter;
  rank: number;
  id: string;
  applied: AppliedConditions;
  report?: ReportInteraction;
  duplicates?: ReactNode;
  heading: "h3" | "h4";
  summaryHref?: string;
  source?: CitedSource;
  /** What the card shows after a press on its button. */
  children: ReactNode;
}) {
  const m = useMessages();
  const title = useId();
  const details = useId();
  const [open, setOpen] = useState(false);
  const reportClick = () => {
    reportDatasetOpen(report, card, rank);
  };
  return (
    <Source value={source}>
      <article
        className="result-card"
        id={id}
        tabIndex={-1}
        aria-labelledby={title}
      >
        <div className="card-heading">
          <span className="card-rank">{rank}.</span>
          <Heading className="card-title" id={title}>
            <DatasetLink {...{ card, matchTopic }} onOpen={reportClick} />
          </Heading>
        </div>
        <CardFacts card={card} applied={applied} />
        {summaryHref && (
          <a className="text-action" href={summaryHref}>
            {m.backToOverview}
          </a>
        )}
        <CardNotes card={card} />
        <CardText {...{ card, matchTopic }} whole={open} />
        {/* The open card lists all files. */}
        {!open && <FittingFiles card={card} onOpen={reportClick} />}
        <FormatNote card={card} />
        <Unconfirmed card={card} applied={applied} />
        <button
          type="button"
          className="pill card-toggle"
          aria-expanded={open}
          aria-controls={details}
          aria-label={m.labelled(m.cardDetails, datasetName(card.title, m))}
          onClick={({ currentTarget }) => {
            if (!open) setOpen(true);
            // The text above gets shorter.
            else
              keepInPlace(currentTarget, () => {
                setOpen(false);
              });
          }}
        >
          {m.cardDetails}
          <Caret />
        </button>
        <FindableGroup
          id={details}
          open={open}
          onFound={() => {
            setOpen(true);
          }}
        >
          {children}
        </FindableGroup>
        {duplicates}
      </article>
    </Source>
  );
}
