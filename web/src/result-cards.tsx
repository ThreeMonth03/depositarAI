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
  ResourceContext,
  ResourceLink,
} from "./api/endpoints";
import { safeDatasetUrl, safePublisherUrl } from "./api/endpoints";
import {
  cardArea,
  cardFiles,
  cardPeriod,
  countyNames,
  datasetLanguage,
  datasetName,
  datasetTitle,
  fileName,
  fileTitle,
  formatMatch,
  lacksFiles,
  licenceText,
  noteText,
  processingSteps,
} from "./card-facts";
import { CsvPreview } from "./csv-preview";
import type { PublicFilterExample } from "./generated/public-types";
import type { TopicHighlighter } from "./highlight-topic";
import { getLocale, useMessages } from "./locale";
import { CoverageMap } from "./map-search";
import type { AppliedConditions } from "./result-conditions";
import { gap, goal, unknownFields, unknownLabel } from "./result-conditions";
import { downloadCitation } from "./search/export";
import { CardFeedback } from "./search-feedback";

type SourceField = OverviewSentence["field"];
const Source = createContext<Pick<OverviewSentence, "field" | "resource_id">>(
  {},
);

function useSourceField(field: SourceField, resourceId?: string) {
  const selected = useContext(Source);
  const m = useMessages();
  return field &&
    selected.field === field &&
    (!selected.resource_id || selected.resource_id === resourceId)
    ? {
        "data-source-field": field,
        "aria-description": m.sourceField[field],
      }
    : undefined;
}

function UnknownNote({
  card,
  applied,
}: {
  card: Card;
  applied: AppliedConditions;
}) {
  const m = useMessages();
  const fields = unknownFields(card).filter((field) => field !== "place");
  if (fields.length === 0 && card.condition_parts.place === "unknown")
    return null;
  const reasons = fields.map((field) => {
    const wanted = applied ? goal(field, applied) : "";
    return gap(card, field) + (wanted ? m.unknownWork(wanted) : "");
  });
  return (
    <details className="unknown">
      <summary>{unknownLabel(fields)}</summary>
      <p>
        {m.sentenceEnd(
          reasons.length > 0
            ? reasons.join(m.detailSeparator)
            : m.incompleteMetadata,
        )}
      </p>
    </details>
  );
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
  title,
  onOpen,
  children,
}: {
  href: string;
  title?: string;
  onOpen?: () => void;
  children: ReactNode;
}) {
  return (
    <a
      href={href}
      title={title}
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
  onOpen,
}: {
  resource: ResourceLink;
  onOpen?: () => void;
}) {
  const m = useMessages();
  const href = safeDatasetUrl(resource.url);
  const name = breakable(fileTitle(resource.name, href, m));
  if (!href) return <span>{name}</span>;
  return (
    <CatalogLink href={href} onOpen={onOpen}>
      {name}{" "}
    </CatalogLink>
  );
}

// The catalog stores at most 320 Unicode code points of PDF text.
function fileExcerpt(text: string) {
  if (Array.from(text).length !== 320 || /(?:…|\.\.\.)\s*$/.test(text))
    return text;
  return text.replace(/(?<=\s)[a-zA-Z0-9]{1,32}$/, "").trimEnd() + "…";
}

function ResourcePreview({
  resource,
  descriptions,
  onOpen,
}: {
  resource: ResourceContext;
  descriptions: Card["presentation"];
  onOpen: () => void;
}) {
  const m = useMessages();
  const url = safeDatasetUrl(resource.url);
  const filename = useSourceField("filename", resource.resource_id);
  const column = useSourceField("column", resource.resource_id);
  const excerpt = useSourceField("excerpt", resource.resource_id);
  const format = useSourceField("format");
  const name = (
    <span {...(resource.name.trim() && filename)}>
      {breakable(fileTitle(resource.name, url, m))}
    </span>
  );
  return (
    <div className="resource-context">
      <div className="resource-name">
        <span {...format}>{resource.format}</span>
        {url ? (
          <CatalogLink href={url} title={resource.name} onOpen={onOpen}>
            {name}{" "}
          </CatalogLink>
        ) : (
          name
        )}
      </div>
      {resource.format === "CSV" ? (
        <CsvPreview
          file={resource}
          descriptions={descriptions?.file_descriptions}
          source={column}
        />
      ) : (
        <details>
          <summary>{m.fileExcerpt}</summary>
          <p {...excerpt}>{fileExcerpt(resource.excerpt)}</p>
        </details>
      )}
    </div>
  );
}

export function cardAnchor(anchor: string, rank: number): string {
  return `result-${anchor}-${String(rank)}`;
}

/** Who publishes the dataset, under which licence, and how much there is. */
function CardSource({ card }: { card: Card }) {
  const m = useMessages();
  const { licence, file_count: files } = card;
  const publisher = useSourceField("publisher");
  const facts: string[] = [];
  // Only null means that no licence is given. A reply that an older site
  // stored has neither fact.
  if (licence !== undefined)
    facts.push(licence ? licenceText(licence, m) : m.noLicence);
  // Without a file to open, the number would mislead.
  const showCount = files !== undefined && !lacksFiles(card);
  return (
    <span className="card-source">
      <span {...(card.organization_title && publisher)}>
        {card.organization_title || m.siteName}
      </span>
      {facts.map((fact) => "\u00a0· " + fact)}
      {showCount && (
        <>
          {"\u00a0· "}
          <span className="card-file-count">{m.fileCount(files)}</span>
        </>
      )}
      {"\u00a0· "}
      <DescriptionCheck card={card} />
    </span>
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
              <a
                href={href}
                target="_blank"
                rel="noopener noreferrer"
                aria-label={m.publisherPageOf(card.organization_title)}
              >
                {m.publisherPage} <span aria-hidden="true">↗</span>
              </a>
            </>
          )}
        </p>
      )
    );
  });
}

function DatasetChip({
  label,
  name,
  explanation,
  field,
}: {
  field?: "place" | "period" | "format";
  label: string;
  name: string;
  explanation?: string;
}) {
  const mark = useSourceField(field);
  if (explanation) {
    return (
      <details className="chip-details">
        <summary className="dataset-chip" aria-label={name} {...mark}>
          {label}
        </summary>
        <p>{explanation}</p>
      </details>
    );
  }
  return (
    <span className="dataset-chip" role="group" aria-label={name} {...mark}>
      <span aria-hidden="true">{label}</span>
    </span>
  );
}

function AreaCoverage(card: Card) {
  const m = useMessages();
  const area = cardArea(card, m);
  if (!area) {
    return (
      <DatasetChip
        label={m.placeRelation.unknown}
        name={m.coverageArea(m.placeRelation.unknown)}
        explanation={m.sentenceEnd(m.placeMissing)}
      />
    );
  }
  const { coverage_source: source } = card;
  return (
    <DatasetChip
      field="place"
      label={area.short}
      name={m.coverageArea(area.full)}
      explanation={source && m.areaSource[source]}
    />
  );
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

function CardResources({
  card,
  reportClick,
}: {
  card: Card;
  reportClick: () => void;
}) {
  const m = useMessages();
  if (!card.matched_resources?.length && !card.resource_context.length)
    return null;
  return (
    <div className="resource-contexts" aria-label={m.resultFiles}>
      {cardFiles(card).map((resource) =>
        "resource_id" in resource ? (
          <ResourcePreview
            key={resource.url}
            resource={resource}
            descriptions={card.presentation}
            onOpen={reportClick}
          />
        ) : (
          <div className="resource-context" key={resource.url}>
            <div className="resource-name">
              {resource.format && <span>{resource.format}</span>}
              <ResourceLanding resource={resource} onOpen={reportClick} />
            </div>
          </div>
        ),
      )}
    </div>
  );
}

function CardCoverage({
  card,
  applied,
}: {
  card: Card;
  applied: AppliedConditions;
}) {
  const m = useMessages();
  const language = datasetLanguage(card, m);
  const { coverage: timeCoverage, filename } = cardPeriod(card, m);
  return (
    <div className="format-tags" aria-label={m.datasetInfo}>
      {timeCoverage && (
        <DatasetChip
          field="period"
          label={timeCoverage}
          name={m.coverageTime(timeCoverage)}
        />
      )}
      {applied?.time && card.time_relation && (
        <span className="time-relation">
          {m.timeRelation[card.time_relation]}
        </span>
      )}
      <AreaCoverage {...card} />
      {card.resource_formats.map((format) => (
        <DatasetChip
          field="format"
          key={format}
          label={format}
          name={m.cardFormat(format)}
        />
      ))}
      {filename && <span>{filename}</span>}
      {language && <span>{language}</span>}
      {card.condition_status === "unknown" && (
        <UnknownNote card={card} applied={applied} />
      )}
    </div>
  );
}

// The clamp hides lines without removing their text. A match can cross
// the text nodes on either side of the previous mark after a resize.
function visibleMatch(excerpt: HTMLElement, start: number, end: number) {
  const range = document.createRange();
  const nodes = document.createTreeWalker(excerpt, NodeFilter.SHOW_TEXT);
  let offset = 0;
  for (let node = nodes.nextNode(); node; node = nodes.nextNode()) {
    const next = offset + (node.textContent ?? "").length;
    if (start >= offset && start < next) range.setStart(node, start - offset);
    if (end <= next) {
      range.setEnd(node, end - offset);
      const box = range.getBoundingClientRect();
      return (
        box.height > 0 && box.bottom <= excerpt.getBoundingClientRect().bottom
      );
    }
    offset = next;
  }
  return false;
}

function CardDescription({
  card,
  matchTopic,
}: {
  card: Card;
  matchTopic: TopicHighlighter;
}) {
  const m = useMessages();
  const [expanded, setExpanded] = useState(false);
  const description = useId();
  const source = useSourceField("description");
  const lang = textLanguage(card, card.snippet);
  const excerpt = useRef<HTMLParagraphElement>(null);
  const clamped = !expanded && card.snippet.length > 120;
  const [preview, setPreview] = useState(() => matchTopic(card.snippet));
  useEffect(() => {
    const element = excerpt.current;
    if (!element || !clamped) return undefined;
    const measure = () => {
      // A folded list has no visible lines to measure. The observer
      // measures them when the list opens.
      if ("checkVisibility" in element && !element.checkVisibility()) return;
      setPreview(
        matchTopic(card.snippet, ({ start, end }) =>
          visibleMatch(element, start, end),
        ),
      );
    };
    const observer = new ResizeObserver(measure);
    observer.observe(element);
    document.fonts.addEventListener("loadingdone", measure);
    return () => {
      observer.disconnect();
      document.fonts.removeEventListener("loadingdone", measure);
    };
  }, [card.snippet, clamped, matchTopic]);
  const span = clamped ? preview : matchTopic(card.snippet);
  if (card.snippet.length <= 120)
    return card.snippet ? (
      <p className="excerpt" lang={lang} {...source}>
        <MarkedText text={card.snippet} span={span} />
      </p>
    ) : null;
  const action = card.snippet_truncated ? m.expandExcerpt : m.expandDescription;
  return (
    <>
      <p
        {...source}
        ref={excerpt}
        id={description}
        className={expanded ? "excerpt" : "excerpt clamped"}
        lang={lang}
      >
        <MarkedText text={card.snippet} span={span} />
      </p>
      <button
        type="button"
        className="description-toggle"
        aria-expanded={expanded}
        aria-controls={description}
        aria-label={m.descriptionAction(
          expanded ? m.collapseDescription : action,
          datasetName(card.title, m),
        )}
        onClick={() => {
          setExpanded(!expanded);
        }}
      >
        {expanded ? m.collapseDescription : action}
      </button>
    </>
  );
}

function MissingLinks({ card }: { card: Card }) {
  const m = useMessages();
  const names = card.presentation?.missing_links ?? [];
  return (
    <>
      {names.length > 0 && (
        <details>
          <summary>
            {lacksFiles(card) ? m.namedFiles : m.missingFileLinks}
          </summary>
          <ul>
            {names.map((name, index) => (
              <li key={index}>{fileName(name, m)}</li>
            ))}
          </ul>
        </details>
      )}
    </>
  );
}

function CardDetails({
  card,
  matchTopic,
  applied,
  reportClick,
}: {
  card: Card;
  matchTopic: TopicHighlighter;
  applied: AppliedConditions;
  reportClick: () => void;
}) {
  const m = useMessages();
  const { summary, file_names: names } = card.presentation ?? {};
  const process = processingSteps(card);
  const match = formatMatch(card, m);
  return (
    <>
      {summary && summary.source !== "process_step" && (
        <p className="excerpt">
          <strong className="summary-source">
            {m.summarySources[summary.source]}
          </strong>{" "}
          <span lang={textLanguage(card, summary.text)}>{summary.text}</span>
        </p>
      )}
      {card.presentation?.file_descriptions?.map(({ name, text }) => (
        <p className="excerpt" key={text}>
          <strong className="summary-source">
            {m.summarySources.resource_description} {name}
          </strong>{" "}
          <span lang={textLanguage(card, text)}>{text}</span>
        </p>
      ))}
      {names && (
        <p className="excerpt">
          <strong className="summary-source">{m.namesOfFiles}</strong>{" "}
          <span>{names.join(m.listSeparator)}</span>
        </p>
      )}
      <CardDescription {...{ card, matchTopic }} />
      {process && (
        <details className="process-step">
          <summary>{m.processStep}</summary>
          <p className="excerpt" lang={textLanguage(card, process)}>
            {process}
          </p>
        </details>
      )}
      <CardResources card={card} reportClick={reportClick} />
      <MissingLinks card={card} />
      <CardCoverage card={card} applied={applied} />
      {match && (
        <p className="format-match" title={`${match.name} · ${match.text}`}>
          <span>{match.name}</span> · {match.text}
        </p>
      )}
    </>
  );
}

/** Open the page that the website server writes about a dataset. */
function DescriptionCheck({ card }: { card: Card }) {
  const m = useMessages();
  return (
    <a
      href={`/dataset/${card.dataset_id}?lang=${getLocale()}`}
      target="_blank"
      rel="noopener"
      aria-label={m.descriptionCheckOf(card.title.trim() || m.untitledDataset)}
    >
      {m.descriptionCheck}
    </a>
  );
}

function Cite({ card }: { card: Card }) {
  const m = useMessages();
  const [failed, setFailed] = useState(false);
  const title = card.title.trim();
  const url = safeDatasetUrl(card.url);
  if (!url || !title) return null;
  return (
    <>
      <button
        className="cite"
        type="button"
        aria-label={m.citeDataset(title)}
        onClick={() => {
          try {
            downloadCitation(card, url);
            setFailed(false);
          } catch {
            setFailed(true);
          }
        }}
      >
        {m.cite}
      </button>
      {failed && <span role="alert">{m.citationFailed}</span>}
    </>
  );
}

export function ResultCard({
  card,
  matchTopic,
  rank,
  id,
  applied,
  weak,
  report,
  duplicates,
  selection,
  heading: Heading,
  summaryHref,
  field,
  resource_id,
}: {
  card: Card;
  matchTopic: TopicHighlighter;
  rank: number;
  id: string;
  applied: AppliedConditions;
  weak: boolean;
  report?: ReportInteraction;
  duplicates?: ReactNode;
  selection?: ReactNode;
  heading: "h3" | "h4";
  summaryHref?: string;
  field?: SourceField;
  resource_id?: OverviewSentence["resource_id"];
}) {
  const m = useMessages();
  const target = { dataset_id: card.dataset_id, rank };
  const title = useId();
  const counties = card.coverage_counties;
  const names = countyNames(counties);
  const reportClick = () => {
    reportDatasetOpen(report, card, rank);
  };
  return (
    <Source value={{ field, resource_id }}>
      <article
        className="result-card"
        id={id}
        tabIndex={id ? -1 : undefined}
        aria-labelledby={title}
      >
        <Heading className="card-title" id={title}>
          <DatasetLink {...{ card, matchTopic }} onOpen={reportClick} />
        </Heading>
        <div className="card-byline">
          <CardSource card={card} />
          <span className="card-marks">
            {summaryHref && <a href={summaryHref}>{m.backToOverview}</a>}
            <Cite card={card} />
            {weak && <span className="weak-label">{m.weakerLabel}</span>}
            <span className="card-rank">{String(rank).padStart(2, "0")}</span>
          </span>
        </div>
        <CardNotes card={card} />
        <CardDetails
          {...{ card, matchTopic }}
          applied={applied}
          reportClick={reportClick}
        />
        {counties && names?.length ? (
          <CoverageMap
            area={applied?.place ?? undefined}
            coverage={counties}
            label={names.join(m.listSeparator)}
          />
        ) : null}
        {selection}
        <CardFeedback {...target} />
        {duplicates}
      </article>
    </Source>
  );
}
