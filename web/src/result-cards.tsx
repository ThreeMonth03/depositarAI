import type { ReactNode } from "react";
import { useId, useState } from "react";

import type {
  Card,
  ReportInteraction,
  ResourceContext,
  ResourceLink,
} from "./api/endpoints";
import { publisherPages, safeDatasetUrl } from "./api/endpoints";
import { languageLabel, valueLabel } from "./condition-tools";
import { useMessages } from "./locale";
import type { Messages } from "./locale-zh-tw";
import { areaLabel } from "./map-area";
import type { AppliedConditions } from "./result-conditions";
import {
  coverageLabel,
  gap,
  goal,
  unknownFields,
  unknownLabel,
} from "./result-conditions";
import { CardFeedback } from "./search-feedback";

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
          <summary>{m.csvExcerpt}</summary>
          <div
            className="resource-columns"
            // The columns scroll sideways, so the keyboard must be able to reach them.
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

const MAX_LICENCE_LENGTH = 60;

function licenceText(
  licence: NonNullable<Card["licence"]>,
  m: Messages,
): string {
  if ("id" in licence) {
    const name = valueLabel("licence", licence.id);
    // A page that is still open after a release may not know the name.
    return name === licence.id ? m.ownLicence(name) : name;
  }
  const letters = Array.from(licence.text);
  // The words of a publisher don't always say that they are a licence.
  return m.ownLicence(
    letters.length > MAX_LICENCE_LENGTH
      ? letters.slice(0, MAX_LICENCE_LENGTH).join("").trimEnd() + "…"
      : licence.text,
  );
}

/** Whether a note says that there is no file to open. */
const lacksFiles = ({ notes, file_count: files, presentation }: Card) =>
  notes && files === (presentation?.missing_links?.length ?? 0);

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
  // A newer site can have a note that this page has no text for.
  const texts: Partial<Record<string, Partial<Record<string, string>>>> =
    m.cardNotes;
  return card.notes?.map(({ condition, value, url }) => {
    const text = texts[condition]?.[value];
    const href = url && safeDatasetUrl(url, publisherPages);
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
  const names = counties?.flatMap((code) => areaLabel(`county:${code}`) ?? []);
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

function CardTitle({ card, fallback }: { card: Card; fallback: string }) {
  const title = card.title.trim();
  return title ? <span lang={titleLanguage(card)}>{title}</span> : fallback;
}

// This function is older than the limit. Its ceiling in web/eslint.config.js
// keeps it from growing.
// eslint-disable-next-line complexity
export function ResultCard({
  card,
  rank,
  id,
  applied,
  weak,
  report,
  duplicates,
  heading: Heading,
}: {
  card: Card;
  rank: number;
  id?: string;
  applied: AppliedConditions;
  weak: boolean;
  report?: ReportInteraction;
  duplicates?: ReactNode;
  heading: "h3" | "h4";
}) {
  const m = useMessages();
  const [expanded, setExpanded] = useState(false);
  const description = useId();
  const url = safeDatasetUrl(card.url);
  const {
    summary,
    filename_years = [],
    missing_links = [],
  } = card.presentation ?? {};
  const collapsible = card.snippet.length > 120;
  const target = { dataset_id: card.dataset_id, rank };
  const timeCoverage = coverageLabel(card.temporal_coverage);
  function reportClick() {
    void report?.({ action: "result_click", ...target }).catch(() => {});
  }
  return (
    <article className="result-card" id={id} tabIndex={id ? -1 : undefined}>
      <Heading className="card-title">
        {url ? (
          <a
            href={url}
            target="_blank"
            rel="noopener noreferrer"
            onClick={reportClick}
            onAuxClick={(event) => {
              if (event.button === 1) reportClick();
            }}
          >
            <CardTitle card={card} fallback={m.viewDataset} />
            <span aria-hidden="true">↗</span>
          </a>
        ) : (
          <CardTitle card={card} fallback={m.untitledDataset} />
        )}
      </Heading>
      <div className="card-byline">
        <CardSource card={card} />
        <span className="card-marks">
          {weak && <span className="weak-label">{m.weakerLabel}</span>}
          <span className="card-rank">{String(rank).padStart(2, "0")}</span>
        </span>
      </div>
      <CardNotes card={card} />
      {summary && (
        <p className="excerpt">
          <strong className="summary-source">
            {m.summarySources[summary.source]}
          </strong>{" "}
          {summary.text}
        </p>
      )}
      {card.snippet && (
        <p
          id={collapsible ? description : undefined}
          className={collapsible && !expanded ? "excerpt clamped" : "excerpt"}
        >
          {card.snippet}
        </p>
      )}
      {collapsible && (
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
      )}
      {(card.matched_resources?.length || card.resource_context.length) > 0 && (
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
      )}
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
      <div className="format-tags" aria-label={m.datasetInfo}>
        {timeCoverage && (
          <DatasetChip
            label={timeCoverage}
            name={m.coverageTime(timeCoverage)}
          />
        )}
        <AreaCoverage {...card} />
        {card.resource_formats.map((format) => (
          <DatasetChip
            key={format}
            label={format}
            name={m.cardFormat(format)}
          />
        ))}
        {filename_years.length > 0 && (
          <span>{m.filenameYears(filename_years.join(m.listSeparator))}</span>
        )}
        {card.language?.length ? (
          <span>{card.language.map(languageLabel).join(m.listSeparator)}</span>
        ) : card.inferred_language ? (
          <span>
            {m.inferredLanguage(languageLabel(card.inferred_language))}
          </span>
        ) : null}
        {card.condition_status === "unknown" && (
          <UnknownNote card={card} applied={applied} />
        )}
      </div>
      <CardFeedback {...target} />
      {duplicates}
    </article>
  );
}
