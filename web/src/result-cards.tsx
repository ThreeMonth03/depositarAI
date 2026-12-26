import type { ReactNode } from "react";
import { useId, useState } from "react";

import type {
  Card,
  ReportInteraction,
  ResourceContext,
  ResourceLink,
} from "./api/endpoints";
import { safeDatasetUrl, safePublisherUrl } from "./api/endpoints";
import {
  countyNames,
  datasetLanguage,
  lacksFiles,
  licenceText,
  noteText,
} from "./card-facts";
import { useMessages } from "./locale";
import type { AppliedConditions } from "./result-conditions";
import {
  coverageLabel,
  gap,
  goal,
  unknownFields,
  unknownLabel,
} from "./result-conditions";
import { downloadCitation } from "./search/export";
import { CardFeedback } from "./search-feedback";
import type { TopicMatcher } from "./topic-match";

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

export function ResourceLanding({
  resource,
  onOpen,
}: {
  resource: ResourceLink;
  onOpen?: () => void;
}) {
  const href = safeDatasetUrl(resource.url);
  if (!href) return <span>{resource.name}</span>;
  return (
    <a
      href={href}
      target="_blank"
      rel="noopener noreferrer"
      onClick={onOpen}
      onAuxClick={(event) => {
        if (event.button === 1) onOpen?.();
      }}
    >
      {resource.name} <span aria-hidden="true">↗</span>
    </a>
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
  onOpen,
}: {
  resource: ResourceContext;
  onOpen: () => void;
}) {
  const m = useMessages();
  const url = safeDatasetUrl(resource.url);
  return (
    <div className="resource-context">
      <div className="resource-name">
        <span>{resource.format}</span>
        {url ? (
          <a
            href={url}
            title={resource.name}
            target="_blank"
            rel="noopener noreferrer"
            onClick={onOpen}
            onAuxClick={(event) => {
              if (event.button === 1) onOpen();
            }}
          >
            {resource.name.trim() || m.openFileSource}{" "}
            <span aria-hidden="true">↗</span>
          </a>
        ) : (
          resource.name
        )}
      </div>
      {resource.format === "CSV" ? (
        <details>
          <summary>
            {resource.matching_columns ? (
              <span className="matching-columns">
                {resource.matching_columns
                  .map((index) => resource.columns[index])
                  .join(m.listSeparator)}
              </span>
            ) : (
              m.csvExcerpt
            )}
          </summary>
          <div
            className="resource-columns"
            // Keyboard users must be able to scroll the columns sideways.
            // eslint-disable-next-line jsx-a11y-x/no-noninteractive-tabindex
            tabIndex={0}
            aria-label={m.csvExcerptLabel}
          >
            {resource.columns.map((column, index) => (
              <code key={index}>{column}</code>
            ))}
          </div>
        </details>
      ) : (
        <details>
          <summary>{m.fileExcerpt}</summary>
          <p>{fileExcerpt(resource.excerpt)}</p>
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
  const facts = [card.organization_title || m.siteName];
  // Only null means that no licence is given. A reply that an older site
  // stored has neither fact.
  if (licence !== undefined)
    facts.push(licence ? licenceText(licence, m) : m.noLicence);
  // Without a file to open, the number would mislead.
  if (files !== undefined && !lacksFiles(card)) facts.push(m.fileCount(files));
  return <span className="card-source">{facts.join("\u00a0· ")}</span>;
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
}: {
  label: string;
  name: string;
  explanation?: string;
}) {
  if (explanation) {
    return (
      <details className="chip-details">
        <summary className="dataset-chip" aria-label={name}>
          {label}
        </summary>
        <p>{explanation}</p>
      </details>
    );
  }
  return (
    <span className="dataset-chip" role="group" aria-label={name}>
      <span aria-hidden="true">{label}</span>
    </span>
  );
}

function AreaCoverage({
  coverage_counties: counties,
  coverage_source: source,
}: Card) {
  const m = useMessages();
  const names = countyNames(counties);
  if (!names) {
    return (
      <DatasetChip
        label={m.unknownArea}
        name={m.coverageArea(m.unknownArea)}
        explanation={m.sentenceEnd(m.placeMissing)}
      />
    );
  }
  const full = names.join(m.listSeparator) || m.mappedArea;
  const short =
    names.length > 2
      ? m.areaMore(names.slice(0, 2).join(m.listSeparator), names.length - 2)
      : full;
  return (
    <DatasetChip
      label={short}
      name={m.coverageArea(full)}
      explanation={source && m.areaSource[source]}
    />
  );
}

/**
 * Name the language of a title, so that a screen reader uses the right voice.
 * The card tells the language of the data. Without letters that fit to it, the
 * title can be in another one.
 */
function titleLanguage({ title, language, inferred_language }: Card) {
  const languages = language?.length ? language : [inferred_language];
  const letters = title.replace(/\P{L}/gu, "");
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
  matchTopic,
}: {
  text: string;
  matchTopic?: TopicMatcher;
}) {
  const span = matchTopic?.(text);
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
  fallback,
  matchTopic,
}: {
  card: Card;
  fallback: string;
  matchTopic?: TopicMatcher;
}) {
  const title = card.title.trim();
  return title ? (
    <span lang={titleLanguage(card)}>
      <MarkedText {...{ matchTopic }} text={title} />
    </span>
  ) : (
    fallback
  );
}

export function DatasetLink({
  card,
  matchTopic,
  onOpen,
}: {
  card: Card;
  matchTopic?: TopicMatcher;
  onOpen: () => void;
}) {
  const m = useMessages();
  const url = safeDatasetUrl(card.url);
  if (!url)
    return <CardTitle {...{ card, matchTopic }} fallback={m.untitledDataset} />;
  return (
    <a
      href={url}
      target="_blank"
      rel="noopener noreferrer"
      onClick={onOpen}
      onAuxClick={(event) => {
        if (event.button === 1) onOpen();
      }}
    >
      <CardTitle {...{ card, matchTopic }} fallback={m.viewDataset} />
      <span aria-hidden="true">↗</span>
    </a>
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
      {card.matched_resources
        ?.filter(
          (matched) =>
            !card.resource_context.some(
              (preview) => preview.url === matched.url,
            ),
        )
        .map((resource) => (
          <div className="resource-context" key={resource.url}>
            <div className="resource-name">
              {resource.format && <span>{resource.format}</span>}
              <ResourceLanding resource={resource} onOpen={reportClick} />
            </div>
          </div>
        ))}
      {card.resource_context.map((resource) => (
        <ResourcePreview
          key={resource.resource_id}
          resource={resource}
          onOpen={reportClick}
        />
      ))}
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
  const filename_years = card.presentation?.filename_years ?? [];
  const language = datasetLanguage(card, m);
  const timeCoverage = coverageLabel(card.temporal_coverage);
  return (
    <div className="format-tags" aria-label={m.datasetInfo}>
      {timeCoverage && (
        <DatasetChip label={timeCoverage} name={m.coverageTime(timeCoverage)} />
      )}
      {applied?.time && card.time_relation && (
        <span className="time-relation">
          {m.timeRelation[card.time_relation]}
        </span>
      )}
      <AreaCoverage {...card} />
      {card.resource_formats.map((format) => (
        <DatasetChip key={format} label={format} name={m.cardFormat(format)} />
      ))}
      {filename_years.length > 0 && (
        <span>{m.filenameYears(filename_years.join(m.listSeparator))}</span>
      )}
      {language && <span>{language}</span>}
      {card.condition_status === "unknown" && (
        <UnknownNote card={card} applied={applied} />
      )}
    </div>
  );
}

function CardDescription({
  card,
  matchTopic,
}: {
  card: Card;
  matchTopic: TopicMatcher;
}) {
  const m = useMessages();
  const [expanded, setExpanded] = useState(false);
  const description = useId();
  if (card.snippet.length <= 120)
    return card.snippet ? (
      <p className="excerpt">
        <MarkedText {...{ matchTopic }} text={card.snippet} />
      </p>
    ) : null;
  return (
    <>
      <p id={description} className={expanded ? "excerpt" : "excerpt clamped"}>
        <MarkedText {...{ matchTopic }} text={card.snippet} />
      </p>
      <button
        type="button"
        className="description-toggle"
        aria-expanded={expanded}
        aria-controls={description}
        aria-label={m.descriptionAction(
          expanded,
          card.title.trim() || m.untitledDataset,
        )}
        onClick={() => {
          setExpanded(!expanded);
        }}
      >
        {expanded ? m.collapseDescription : m.expandDescription}
      </button>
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
  matchTopic: TopicMatcher;
  applied: AppliedConditions;
  reportClick: () => void;
}) {
  const m = useMessages();
  const { summary, process_step, missing_links = [] } = card.presentation ?? {};
  const process =
    summary?.source === "process_step" ? summary.text : process_step;
  return (
    <>
      {summary && summary.source !== "process_step" && (
        <p className="excerpt">
          <strong className="summary-source">
            {m.summarySources[summary.source]}
          </strong>{" "}
          {summary.text}
        </p>
      )}
      {card.presentation?.file_descriptions?.map(({ name, text }) => (
        <p className="excerpt" key={text}>
          <strong className="summary-source">
            {m.summarySources.resource_description} {name}
          </strong>{" "}
          {text}
        </p>
      ))}
      <CardDescription {...{ card, matchTopic }} />
      {process && (
        <details className="process-step">
          <summary>{m.processStep}</summary>
          <p className="excerpt">{process}</p>
        </details>
      )}
      <CardResources card={card} reportClick={reportClick} />
      {missing_links.length > 0 && (
        <details>
          <summary>
            {lacksFiles(card) ? m.namedFiles : m.missingFileLinks}
          </summary>
          <ul>
            {missing_links.map((name, index) => (
              <li key={index}>{name || m.unnamedFile}</li>
            ))}
          </ul>
        </details>
      )}
      <CardCoverage card={card} applied={applied} />
    </>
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
}: {
  card: Card;
  matchTopic: TopicMatcher;
  rank: number;
  id?: string;
  applied: AppliedConditions;
  weak: boolean;
  report?: ReportInteraction;
  duplicates?: ReactNode;
  selection?: ReactNode;
  heading: "h3" | "h4";
}) {
  const m = useMessages();
  const target = { dataset_id: card.dataset_id, rank };
  const reportClick = () => {
    reportDatasetOpen(report, card, rank);
  };
  return (
    <article className="result-card" id={id} tabIndex={id ? -1 : undefined}>
      <Heading className="card-title">
        <DatasetLink {...{ card, matchTopic }} onOpen={reportClick} />
      </Heading>
      <div className="card-byline">
        <CardSource card={card} />
        <span className="card-marks">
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
      {selection}
      <CardFeedback {...target} />
      {duplicates}
    </article>
  );
}
