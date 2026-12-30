import type {
  Card,
  CatalogField,
  FormatCondition,
  OverviewSentence,
  Reply,
  SearchConditions,
  SearchState,
  TemporalCoverage,
} from "../api/endpoints";
import {
  catalogFields,
  isConditionField,
  isPlaceKey,
  safeDatasetUrl,
} from "../api/endpoints";
import { isRecord } from "../api/errors";
import { countyNames, datasetTitle, fileTitle } from "../card-facts";
import limits from "../generated/limits";
import { PUBLIC_WARNINGS } from "../generated/public-types";
import { getMessages } from "../locale";
import { isAreaPreference } from "../map-area";
import { EXPANDED_RESULT_LIMIT } from "./result-limits";
import { isWeakMatch } from "./result-sections";

function citedFile(sentence: OverviewSentence, cards: Card[]) {
  const { sources, resource_id } = sentence;
  if (!resource_id || sources.length !== 1) return "";
  const files = cards[sources[0] - 1].resource_context;
  const index = files.findIndex((file) => file.resource_id === resource_id);
  if (index < 0) return "";
  const url = safeDatasetUrl(files[index].url);
  // A break inside a name must not start a line that looks like a source.
  const names = files.map((file) =>
    fileTitle(file.name, safeDatasetUrl(file.url), getMessages())
      .replace(/\s+/gu, " ")
      .trim(),
  );
  const name = names[index];
  if (url) return `\n  ${name}\n  ${url}`;
  // Without a link, only their order tells files of the same name apart.
  const same = [...names.keys()].filter((at) => names[at] === name);
  const number = same.indexOf(index) + 1;
  return `\n  ${name}` + (same.length > 1 ? ` (${String(number)})` : "");
}

/** Use the checked ranks from this turn, including cards inside a group. */
export function summaryText(sentences: OverviewSentence[], cards: Card[]) {
  const m = getMessages();
  const ranks = new Set<number>();
  const lines = sentences.map((sentence) => {
    const { sources } = sentence;
    for (const rank of sources) ranks.add(rank);
    const references = sources.map((rank) => `[${String(rank)}]`).join(" ");
    return (
      `${sentence.text.trimEnd()} ${references}` + citedFile(sentence, cards)
    );
  });
  const sources = [...ranks].map((rank) => {
    const card = cards[rank - 1];
    const url = safeDatasetUrl(card.url);
    const title = `[${String(rank)}] ${datasetTitle(card.title, url, m)}`;
    return url ? `${title}\n${url}` : title;
  });
  return [...lines, "", ...sources, "", m.overviewNote].join("\n");
}

export const MAX_EXPORT_BYTES = 1024 * 1024;

type ExportItem = {
  rank: number;
  dataset_id: string;
  title: string;
  organization_title: string;
  url: string | null;
  resource_formats: string[];
  temporal_coverage: Required<TemporalCoverage>;
  condition_status: "match" | "unknown" | "not_checked";
  condition_parts: Card["condition_parts"];
  metadata_modified: string;
  // By the reranker's relevance floor; not_judged when it gave no scores.
  relevance: "relevant" | "weak" | "not_judged";
  // A stored reply can predate each of these fields. Null means no licence.
  licence?: Card["licence"];
  resource_count?: number;
  file_access?: Card["file_access"];
  area?: string;
  area_source?: "metadata" | "text" | "files";
};

export type ResultExportSnapshot = {
  metadata: {
    // 2: conditions-v1 format groups and per-condition labels.
    // 3: literal file-name extension groups and their labels.
    // 4: each item's relevance to the description.
    // 5: coverage source, metadata or the period the title names.
    // 6: optional opaque catalog identifier in browser exports.
    // 7: each item's licence and number of files.
    // 8: listed resources and file access, independent of the count.
    // 9: the full area shown on the card and its source.
    schema_version: 9;
    scope: "displayed_top_k";
    turn_version: number;
    requested_top_k: number;
    result_count: number;
    state: SearchState;
    parsed_conditions: SearchConditions;
    applied_conditions: SearchConditions | null;
    warnings: string[];
    data_version?: string;
    query_context: {
      reference_time: string;
      reference_date: string;
      timezone: string;
    };
    received_at: string;
    received_at_source: "browser_clock";
  };
  items: ExportItem[];
};

export class ResultExportError extends Error {}

function record(value: unknown): Record<string, unknown> {
  if (!isRecord(value)) throw new ResultExportError("invalid_metadata");
  return value;
}

function text(value: unknown, maximum: number): string {
  if (typeof value !== "string" || Array.from(value).length > maximum)
    throw new ResultExportError("invalid_metadata");
  return value;
}

function strings(value: unknown, maximum = 256): string[] {
  if (!Array.isArray(value) || value.length > maximum)
    throw new ResultExportError("invalid_metadata");
  return value.map((item) => text(item, 512));
}

function formats(value: unknown): FormatCondition | null {
  if (value === null) return null;
  const source = record(value);
  if (source.mode !== "any" && source.mode !== "all")
    throw new ResultExportError("invalid_metadata");
  return {
    mode: source.mode,
    include: strings(source.include, 4),
    exclude: strings(source.exclude, 4),
  };
}

function parts(value: Card["condition_parts"]): Card["condition_parts"] {
  const result: Card["condition_parts"] = {};
  for (const [field, label] of Object.entries(record(value))) {
    if (!isConditionField(field)) continue;
    if (label !== "match" && label !== "unknown")
      throw new ResultExportError("invalid_metadata");
    result[field] = label;
  }
  return result;
}

/** Keep the ID of a known licence apart from the words of a publisher. */
function licence(value: Card["licence"]): Card["licence"] {
  if (!value) return value;
  return "id" in value
    ? { id: text(value.id, 512) }
    : { text: text(value.text, 512) };
}

function endpoint(value: unknown): string | null {
  return value === null ? null : text(value, 128);
}

function instant(value: unknown): string {
  const result = text(value, 40);
  if (
    !/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$/.test(
      result,
    ) ||
    !Number.isFinite(Date.parse(result))
  )
    throw new ResultExportError("invalid_metadata");
  return result;
}

function conditions(value: unknown): SearchConditions {
  const source = record(value);
  if (source.place !== null && !isPlaceKey(source.place))
    throw new ResultExportError("invalid_metadata");
  let time: SearchConditions["time"] = null;
  if (source.time !== null) {
    const range = record(source.time);
    if (
      range.field !== "data_coverage" ||
      range.relation !== "overlaps" ||
      range.endpoints !== "inclusive"
    )
      throw new ResultExportError("invalid_metadata");
    time = {
      start: endpoint(range.start),
      end: endpoint(range.end),
      field: "data_coverage",
      relation: "overlaps",
      endpoints: "inclusive",
    };
  }
  return {
    time,
    place: isAreaPreference(source.place) ? null : source.place,
    formats: formats(source.formats),
    ...extensions(source.extensions),
    ...catalogConditions(source),
  };
}

function appliedConditions(value: unknown): SearchConditions | null {
  if (value === null) return null;
  const filters = conditions(value);
  if (
    isAreaPreference(record(value).place) &&
    !filters.time &&
    !filters.formats &&
    !filters.extensions &&
    !catalogFields.some((field) => filters[field])
  )
    return null;
  return filters;
}

// Keep the extension group exactly when the reply carried the field.
function extensions(value: unknown): { extensions?: FormatCondition | null } {
  return value === undefined ? {} : { extensions: formats(value) };
}

function catalogConditions(source: Partial<Record<CatalogField, unknown>>) {
  const result: Pick<SearchConditions, CatalogField> = {};
  for (const field of catalogFields) {
    if (source[field] === undefined) continue;
    const group = formats(source[field]);
    if (group && group.mode !== "any")
      throw new ResultExportError("invalid_metadata");
    result[field] = group && { ...group, mode: "any" };
  }
  return result;
}

function state(value: SearchState): SearchState {
  return {
    topic: text(value.topic, limits.questionCharacters),
    ...(isPlaceKey(value.place) ? { place: value.place } : {}),
    time:
      value.time === null
        ? null
        : {
            start: endpoint(value.time.start),
            end: endpoint(value.time.end),
          },
    formats: formats(value.formats),
    ...extensions(value.extensions),
    ...catalogConditions(value),
    ...(value.unapplied_time
      ? {
          unapplied_time: {
            calendar: "lunar" as const,
            text: text(value.unapplied_time.text, 512),
          },
        }
      : value.unapplied_time === null
        ? { unapplied_time: null }
        : {}),
  };
}

function areaCoverage(card: Card) {
  const counties = card.coverage_counties;
  if (!counties) return {};
  const m = getMessages();
  const names = countyNames(counties);
  // An unrecognized county on an older page is not an empty extent.
  if (names?.length !== counties.length) return {};
  const area = names.join(m.listSeparator) || m.mappedArea;
  const source = card.coverage_source;
  const area_source =
    source === "files" || source === "text" ? source : ("metadata" as const);
  return { area, area_source };
}

/** Project only an accepted turn's displayed public fields, never its extras. */
export function createResultExport(
  reply: Reply,
  requestedTopK: number,
  receivedAt: string,
): ResultExportSnapshot | null {
  const result = reply.result;
  if (result.status !== "ok" || !result.search) return null;
  try {
    const search = result.search;
    if (
      !Number.isInteger(requestedTopK) ||
      requestedTopK < 1 ||
      requestedTopK > EXPANDED_RESULT_LIMIT ||
      !Number.isInteger(reply.version) ||
      reply.version < 1 ||
      reply.version > limits.searchQuestions ||
      search.cards.length > requestedTopK
    )
      return null;
    const referenceDate = text(reply.context_used.reference_date, 10);
    const timezone = text(reply.context_used.timezone, 64);
    if (
      !/^\d{4}-\d{2}-\d{2}$/.test(referenceDate) ||
      !Number.isFinite(Date.parse(referenceDate)) ||
      !timezone.trim()
    )
      return null;
    const relevant = search.relevant_count;
    if (
      relevant !== null &&
      (!Number.isInteger(relevant) ||
        relevant < 0 ||
        relevant > search.cards.length)
    )
      return null;
    const items = search.cards.map((card, index): ExportItem => {
      if (card.rank !== index + 1)
        throw new ResultExportError("invalid_metadata");
      return {
        rank: card.rank,
        dataset_id: text(card.dataset_id, 36),
        title: text(card.title, 512),
        organization_title: text(card.organization_title, 512),
        url: safeDatasetUrl(card.url) ?? null,
        resource_formats: strings(card.resource_formats),
        temporal_coverage: {
          start: endpoint(card.temporal_coverage.start),
          end: endpoint(card.temporal_coverage.end),
          status: card.temporal_coverage.status,
          source: card.temporal_coverage.source ?? "metadata",
        },
        condition_status: card.condition_status,
        condition_parts: parts(card.condition_parts),
        metadata_modified: text(card.metadata_modified, 128),
        relevance:
          relevant === null
            ? "not_judged"
            : isWeakMatch(index, relevant)
              ? "weak"
              : "relevant",
        licence: licence(card.licence),
        resource_count: card.file_count,
        file_access: card.file_access,
        ...areaCoverage(card),
      };
    });
    return {
      metadata: {
        schema_version: 9,
        scope: "displayed_top_k",
        turn_version: reply.version,
        requested_top_k: requestedTopK,
        result_count: items.length,
        state: state(result.state),
        parsed_conditions: conditions(search.parsed_conditions),
        applied_conditions: appliedConditions(search.applied_conditions),
        warnings: search.warnings.filter((code) =>
          PUBLIC_WARNINGS.includes(code),
        ),
        ...(typeof search.data_version === "string" &&
        /^data-[0-9a-f]{24}$/.test(search.data_version)
          ? { data_version: search.data_version }
          : {}),
        query_context: {
          reference_time: instant(reply.context_used.reference_time),
          reference_date: referenceDate,
          timezone,
        },
        received_at: instant(receivedAt),
        received_at_source: "browser_clock",
      },
      items,
    };
  } catch {
    // Export-only metadata failure must not turn a valid search into an error.
    return null;
  }
}

const CSV_FIELDS = [
  "record_type",
  "metadata_json",
  "rank",
  "dataset_id",
  "title",
  "organization_title",
  "url",
  "formats_json",
  "coverage_status",
  "coverage_start",
  "coverage_end",
  "condition_status",
  "condition_parts_json",
  "metadata_modified",
  "relevance",
  "coverage_source",
  "licence_id",
  "licence_text",
  "resource_count",
  "file_access",
  "area",
  "area_source",
] as const;

function csvCell(value: string | number | null): string {
  const raw = value === null ? "" : String(value);
  const formula =
    /^[\s\p{Cc}\p{Cf}]*[=+\-@]/u.test(raw) || /^[\p{Cc}\p{Cf}]/u.test(raw);
  const safe = formula ? "'" + raw : raw;
  return '"' + safe.replaceAll('"', '""') + '"';
}

export function downloadFile(file: {
  content: string;
  mime: string;
  filename: string;
}) {
  const link = document.createElement("a");
  const url = URL.createObjectURL(
    new Blob([file.content], { type: file.mime }),
  );
  try {
    link.href = url;
    link.download = file.filename;
    document.body.append(link);
    link.click();
  } finally {
    link.remove();
    window.setTimeout(() => {
      URL.revokeObjectURL(url);
    }, 0);
  }
}

function citationItem(card: Card, date: number[]) {
  const { author, doi, version } = card.citation ?? {};
  return {
    id: card.dataset_id,
    type: "dataset",
    title: card.title.trim(),
    URL: safeDatasetUrl(card.url),
    author: author ? [{ literal: author }] : undefined,
    publisher: card.organization_title.trim() || undefined,
    DOI: doi,
    version,
    accessed: { "date-parts": [date] },
  };
}

// Each RIS field occupies one line. A title must never start another record.
function risField(tag: string, value: string | undefined) {
  return value
    ? tag + "  - " + value.replace(/[\r\n\u0085\u2028\u2029]+/gu, " ")
    : "";
}

// A comma in an RIS name follows the family name. Our source also puts it
// between people. “Lin, Ming” and “Lin, Ming, Chen, Da” can be either, so such
// a text stays together: pairs that each begin with a single word.
function risAuthors(author = "") {
  return author
    .split(/[;；、，]/u)
    .flatMap((part) => {
      const names = part.split(",").filter((name) => name.trim());
      const pairs = names.length % 2 === 0;
      const inverted = names.every(
        (name, at) => at % 2 || /^\s*[^\s\p{Script=Han}]+\s*$/u.test(name),
      );
      return pairs && inverted ? names.join(",") : names;
    })
    .map((name) => risField("AU", name.trim()));
}

function risRecord(item: ReturnType<typeof citationItem>) {
  const [year, month, day] = item.accessed["date-parts"][0];
  const date = [year, month, day].map((n) => String(n).padStart(2, "0"));
  const lines = [
    "TY  - DATA",
    risField("ID", item.id),
    risField("TI", item.title),
    risField("UR", item.URL),
    ...risAuthors(item.author?.[0].literal),
    risField("PB", item.publisher),
    risField("DO", item.DOI),
    risField("Y2", date.join("/") + "/"),
    item.version &&
      risField("N1", getMessages().comparison.version + " " + item.version),
    "ER  - ",
  ];
  return lines.filter(Boolean).join("\r\n") + "\r\n";
}

export function serializeCitations(
  cards: readonly Card[],
  format: "csl" | "ris",
) {
  const day = new Date();
  const date = [day.getFullYear(), day.getMonth() + 1, day.getDate()];
  const items = cards.map((card) => citationItem(card, date));
  if (format === "csl")
    return {
      content: JSON.stringify(items, null, 2),
      mime: "application/json",
      filename: "citation.json",
    };
  return {
    content: items.map(risRecord).join(""),
    mime: "application/x-research-info-systems;charset=utf-8",
    filename: "citations.ris",
  };
}

export function downloadCitation(card: Card) {
  downloadFile(serializeCitations([card], "csl"));
}

/** Serialize one bounded file; exported_at is distinct from source observation. */
export function serializeResultExport(
  snapshot: ResultExportSnapshot,
  format: "csv" | "json",
  exportedAt = new Date().toISOString(),
): { content: string; mime: string; filename: string } {
  if (
    snapshot.items.length > EXPANDED_RESULT_LIMIT ||
    snapshot.items.length > snapshot.metadata.requested_top_k ||
    snapshot.items.length !== snapshot.metadata.result_count
  )
    throw new ResultExportError("invalid_metadata");
  const source = snapshot.metadata;
  const metadata = {
    schema_version: source.schema_version,
    scope: source.scope,
    turn_version: source.turn_version,
    requested_top_k: source.requested_top_k,
    result_count: source.result_count,
    state: state(source.state),
    parsed_conditions: conditions(source.parsed_conditions),
    applied_conditions: appliedConditions(source.applied_conditions),
    warnings: source.warnings,
    data_version: source.data_version,
    query_context: {
      reference_time: source.query_context.reference_time,
      reference_date: source.query_context.reference_date,
      timezone: source.query_context.timezone,
    },
    received_at: source.received_at,
    received_at_source: source.received_at_source,
    exported_at: instant(exportedAt),
    exported_at_source: "browser_clock",
  };
  const items = snapshot.items.map((item) => ({
    rank: item.rank,
    dataset_id: item.dataset_id,
    title: item.title,
    organization_title: item.organization_title,
    url: item.url,
    resource_formats: item.resource_formats,
    temporal_coverage: {
      start: item.temporal_coverage.start,
      end: item.temporal_coverage.end,
      status: item.temporal_coverage.status,
      source: item.temporal_coverage.source,
    },
    condition_status: item.condition_status,
    condition_parts: parts(item.condition_parts),
    metadata_modified: item.metadata_modified,
    relevance: item.relevance,
    licence: item.licence,
    resource_count: item.resource_count,
    file_access: item.file_access,
    area: item.area,
    area_source: item.area_source,
  }));
  let content: string;
  if (format === "json") {
    content = JSON.stringify({ metadata, items }, null, 2) + "\n";
  } else {
    const rows: (string | number | null)[][] = [
      [...CSV_FIELDS],
      [
        "metadata",
        JSON.stringify(metadata),
        ...Array.from({ length: CSV_FIELDS.length - 2 }, () => ""),
      ],
      ...items.map((item) => [
        "dataset",
        "",
        item.rank,
        item.dataset_id,
        item.title,
        item.organization_title,
        item.url,
        JSON.stringify(item.resource_formats),
        item.temporal_coverage.status,
        item.temporal_coverage.start,
        item.temporal_coverage.end,
        item.condition_status,
        JSON.stringify(item.condition_parts),
        item.metadata_modified,
        item.relevance,
        item.temporal_coverage.source,
        item.licence && "id" in item.licence ? item.licence.id : null,
        item.licence && "text" in item.licence ? item.licence.text : null,
        item.resource_count ?? null,
        item.file_access ?? null,
        item.area ?? null,
        item.area_source ?? null,
      ]),
    ];
    content =
      "\ufeff" +
      rows.map((row) => row.map(csvCell).join(",")).join("\r\n") +
      "\r\n";
  }
  if (new TextEncoder().encode(content).byteLength > MAX_EXPORT_BYTES)
    throw new ResultExportError("too_large");
  return {
    content,
    mime:
      format === "csv"
        ? "text/csv;charset=utf-8"
        : "application/json;charset=utf-8",
    filename: `results-${metadata.turn_version}-${metadata.exported_at.replaceAll(/[:.]/g, "-")}.${format}`,
  };
}
