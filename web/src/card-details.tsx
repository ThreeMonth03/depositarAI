import type { ReactNode } from "react";
import { useState } from "react";

import type {
  Card,
  ReportInteraction,
  ResourceContext,
  ResourceLink,
} from "./api/endpoints";
import { safeDatasetUrl } from "./api/endpoints";
import {
  cardArea,
  cardFiles,
  datasetLanguage,
  datasetName,
  fileName,
  lacksFiles,
  processingSteps,
} from "./card-facts";
import { CsvPreview } from "./csv-preview";
import { FoldoutLabel } from "./foldout-label";
import { getLocale, useMessages } from "./locale";
import { CoverageMap } from "./map-search";
import {
  reportDatasetOpen,
  ResourceLanding,
  textLanguage,
  useSourceField,
} from "./result-cards";
import type { AppliedConditions } from "./result-conditions";
import { coverageLabel } from "./result-conditions";
import { downloadCitation } from "./search/export";
import { CardFeedback } from "./search-feedback";

/** A fact with its name. A long one gets the whole width of a phone. */
function Fact({
  name,
  long,
  children,
}: {
  name: string;
  long?: boolean;
  children: ReactNode;
}) {
  const className = long ? "long" : undefined;
  return (
    <>
      <dt className={className}>{name}</dt>
      <dd className={className}>{children}</dd>
    </>
  );
}

function AreaFact({
  card,
  applied,
}: {
  card: Card;
  applied: AppliedConditions;
}) {
  const m = useMessages();
  const area = cardArea(card, m);
  if (!area) return null;
  const { coverage_counties: counties, coverage_source: source } = card;
  return (
    <Fact name={m.areaFilter}>
      {source ? m.withNote(area.full, m.areaSource[source]) : area.full}
      {counties && counties.length > 0 && (
        <CoverageMap area={applied?.place ?? undefined} coverage={counties} />
      )}
    </Fact>
  );
}

// The catalog stores at most 320 Unicode code points of PDF text.
function fileExcerpt(text: string) {
  if (Array.from(text).length !== 320 || /(?:…|\.\.\.)\s*$/.test(text))
    return text;
  return text.replace(/(?<=\s)[a-zA-Z0-9]{1,32}$/, "").trimEnd() + "…";
}

function FilePreview({
  file,
  descriptions,
}: {
  file: ResourceContext;
  descriptions: Card["presentation"];
}) {
  const m = useMessages();
  const column = useSourceField("column", file.resource_id);
  const excerpt = useSourceField("excerpt", file.resource_id);
  return file.format === "CSV" ? (
    <CsvPreview
      file={file}
      descriptions={descriptions?.file_descriptions}
      source={column}
    />
  ) : (
    <details>
      <FoldoutLabel>{m.fileExcerpt}</FoldoutLabel>
      <p {...excerpt}>{fileExcerpt(file.excerpt)}</p>
    </details>
  );
}

function CardFile({
  file,
  card,
  onOpen,
}: {
  file: ResourceLink | ResourceContext;
  card: Card;
  onOpen: () => void;
}) {
  const preview = "resource_id" in file ? file : undefined;
  const source = useSourceField("filename", preview?.resource_id);
  return (
    <div className="resource-context">
      <div className="resource-name">
        <ResourceLanding
          resource={file}
          source={preview && source}
          onOpen={onOpen}
        />
        {file.format && <span className="file-format">{file.format}</span>}
      </div>
      {preview && (
        <FilePreview file={preview} descriptions={card.presentation} />
      )}
    </div>
  );
}

function FileFacts({ card, onOpen }: { card: Card; onOpen: () => void }) {
  const m = useMessages();
  const files = cardFiles(card);
  const unlinked = card.presentation?.missing_links ?? [];
  return (
    <>
      {files.length > 0 && (
        <Fact name={m.resultFiles} long>
          <div className="resource-contexts">
            {files.map((file) => (
              <CardFile key={file.url} {...{ file, card, onOpen }} />
            ))}
          </div>
        </Fact>
      )}
      {unlinked.length > 0 && (
        // Without any file to open, a note on the card gives the reason.
        <Fact name={lacksFiles(card) ? m.resultFiles : m.unlinkedFiles} long>
          <ul>
            {unlinked.map((name, index) => (
              <li key={index}>{fileName(name, m)}</li>
            ))}
          </ul>
        </Fact>
      )}
    </>
  );
}

function Citation({ card }: { card: Card }) {
  const m = useMessages();
  const [failed, setFailed] = useState(false);
  const title = card.title.trim();
  const url = safeDatasetUrl(card.url);
  if (!url || !title) return null;
  return (
    <>
      <button
        className="text-action"
        type="button"
        aria-label={m.labelled(m.cite, title)}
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

/** Open the page that the website server writes about a dataset. */
function DescriptionCheck({ card }: { card: Card }) {
  const m = useMessages();
  return (
    <a
      className="text-action"
      href={`/dataset/${card.dataset_id}?lang=${getLocale()}`}
      target="_blank"
      rel="noopener"
      aria-label={m.descriptionCheckOf(datasetName(card.title, m))}
    >
      {m.descriptionCheck} <span aria-hidden="true">↗</span>
    </a>
  );
}

/** All that is known about a dataset, and what a visitor can do with it. */
export function CardDetails({
  card,
  rank,
  applied,
  report,
  selection,
}: {
  card: Card;
  rank: number;
  applied: AppliedConditions;
  report?: ReportInteraction;
  selection?: ReactNode;
}) {
  const m = useMessages();
  const period = coverageLabel(card.temporal_coverage);
  const language = datasetLanguage(card, m);
  const years = card.presentation?.filename_years;
  const process = processingSteps(card);
  return (
    <>
      <dl className="card-details">
        {period && <Fact name={m.timeFilter}>{period}</Fact>}
        <AreaFact card={card} applied={applied} />
        {card.resource_formats.length > 0 && (
          <Fact name={m.formatFilter}>
            {card.resource_formats.join(m.listSeparator)}
          </Fact>
        )}
        {language && <Fact name={m.catalogNames.language}>{language}</Fact>}
        {years && years.length > 0 && (
          <Fact name={m.yearsInNames}>{years.join(m.listSeparator)}</Fact>
        )}
        {process && (
          <Fact name={m.processStep} long>
            <p lang={textLanguage(card, process)}>{process}</p>
          </Fact>
        )}
        <FileFacts
          card={card}
          onOpen={() => {
            reportDatasetOpen(report, card, rank);
          }}
        />
      </dl>
      <div className="card-actions">
        {selection}
        <Citation card={card} />
        <DescriptionCheck card={card} />
        <CardFeedback dataset_id={card.dataset_id} rank={rank} />
      </div>
    </>
  );
}
