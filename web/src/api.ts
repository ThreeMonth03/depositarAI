import { localize } from "./locale";
import type { LocalizedText } from "./locale";
import { isMapArea } from "./map-area";

// conditions-v1: a dataset-level format group, or null for no format filter.
// include+any: lists at least one; include+all: lists every one;
// exclude: lists none of them. Absence counts only with complete metadata.
export type FormatCondition = {
  mode: "any" | "all";
  include: string[];
  exclude: string[];
};
// Literal file-name extensions: lowercase, without the leading dot, matched
// exactly ("csv.gz" is one value). Same group semantics as formats.
export type ExtensionCondition = FormatCondition;
export const catalogFields = ["publisher", "data_type", "language"] as const;
export type CatalogField = (typeof catalogFields)[number];
type CatalogConditions = Partial<
  Record<CatalogField, (FormatCondition & { mode: "any" }) | null>
>;
export type CatalogFacets = Partial<
  Record<CatalogField, { value: string; count: number }[]>
>;
export type ConditionField =
  "time" | "place" | "formats" | "extensions" | CatalogField;

export function isConditionField(value: string): value is ConditionField {
  return ["time", "place", "formats", "extensions", ...catalogFields].includes(
    value,
  );
}
type ConditionPart = "match" | "unknown";
export type SearchState = CatalogConditions & {
  topic: string;
  place?: string;
  time: { start: string | null; end: string | null } | null;
  formats: FormatCondition | null;
  extensions?: ExtensionCondition | null;
  unapplied_time?: { calendar: "lunar"; text: string } | null;
};
export type TemporalCoverage = {
  start: string | null;
  end: string | null;
  status: "complete" | "partial" | "absent" | "invalid";
  // "title": no declared dates, so the period the title names; older
  // replies omit it and mean "metadata".
  source?: "metadata" | "title";
};
export type ResourceLink = {
  name: string;
  format: string;
  url: string;
};
export type ResourceContext = {
  resource_id: string;
  name: string;
  format: "CSV" | "PDF";
  url: string;
  columns: string[];
  excerpt: string;
};
export type InferredLanguage = "zho" | "eng";
const summarySources = [
  "remarks",
  "process_step",
  "resource_description",
  "archived_extract",
] as const;
type SummarySource = (typeof summarySources)[number];

function isSummarySource(value: unknown): value is SummarySource {
  return (
    typeof value === "string" &&
    (summarySources as readonly string[]).includes(value)
  );
}

type CardPresentation = {
  summary?: { source: SummarySource; text: string };
  filename_years?: number[];
  missing_links?: string[];
  duplicate_key?: string;
};
export type Card = {
  rank?: number;
  dataset_id: string;
  title: string;
  url: string;
  snippet: string;
  organization_title: string;
  resource_formats: string[];
  temporal_coverage: TemporalCoverage;
  coverage_counties?: string[];
  presentation?: CardPresentation;
  language?: string[];
  inferred_language?: InferredLanguage;
  resource_context: ResourceContext[];
  matched_resources?: ResourceLink[];
  condition_status: "match" | "unknown" | "not_checked";
  // One label per checked condition; which one is still unconfirmed.
  condition_parts: Partial<Record<ConditionField, ConditionPart>>;
  metadata_modified?: string;
};
export type SearchConditions = CatalogConditions & {
  time: {
    start: string | null;
    end: string | null;
    field: "data_coverage";
    relation: "overlaps";
    endpoints: "inclusive";
  } | null;
  place: string | null;
  formats: FormatCondition | null;
  extensions?: ExtensionCondition | null;
};
export type TurnResult = {
  // degraded: the service was busy, so a plain search of the latest text ran
  // with no conditions, reranking or overview; the conditions are unchanged.
  status:
    "ok" | "rejected" | "clarification_required" | "unavailable" | "degraded";
  message: string;
  state: SearchState;
  timing_ms: { total?: number };
  notices?: string[];
  applied_place_label?: string;
  followup_notice?: string;
  catalog_sources?: ResourceLink[];
  version_resource?: { name: string; date: string; url: string };
  comparison_visible_count?: number;
  condition_warning?: string;
  search_anyway?: string;
  search: null | {
    cards: Card[];
    facets?: CatalogFacets;
    warnings: string[];
    data_version?: string;
    parsed_conditions?: SearchConditions;
    applied_conditions?: SearchConditions | null;
    // Condition states of every checked candidate, not only the cards.
    condition_counts?: Record<
      "match" | "unknown" | "outside" | "not_checked",
      number
    >;
    // The first relevant_count cards reach the reranker relevance floor;
    // null when the reranker did not score this search.
    relevant_count: number | null;
  };
};
// The overview cites the first min(relevant_count, OVERVIEW_DATASETS) cards;
// sources are their 1-based ranks.
const OVERVIEW_DATASETS = 5;
export type OverviewSentence = { text: string; sources: number[] };
export type Overview = {
  status: "ok" | "none";
  sentences: OverviewSentence[];
};
export type TracePolicy = {
  available: boolean;
  notice_version: "search-trace-v1" | "search-trace-v2" | "search-trace-v3";
  retention_days: number;
  deletion_contact?: string;
  unavailable_reason?: "unavailable" | "deletion_contact_missing";
};
const CAPTURE_STATUSES = [
  "disabled",
  "ready",
  "queued",
  "captured",
  "oversize",
  "queue_full",
  "session_limit",
  "visitor_limit",
  "total_limit",
  "unavailable",
  "revoked",
  "incomplete",
  "shutdown",
  "projection_invalid",
] as const;
export type CaptureStatus = (typeof CAPTURE_STATUSES)[number];
export type TraceStatus = {
  enabled: boolean;
  test_session_id: string | null;
  notice_version: TracePolicy["notice_version"];
  retention_days: number;
  capture_status: CaptureStatus;
  deletion_status: "none" | "pending" | "complete" | "unavailable";
};
export type Session = {
  token: string;
  version: number;
  expires_in: number;
  trace?: TraceStatus;
  max_turns: number;
};
export type SiteNotice = {
  start: string;
  end: string;
  kind: "scheduled" | "degraded";
  text: string;
};

export type Access = {
  site_notice?: SiteNotice;
  trace_policy?: TracePolicy;
  mode: "private" | "anonymous";
  principal: { kind: "private" | "guest"; id: string | null };
  can_search: true;
  limits: { turns: number | null; window_seconds: number | null };
};
const conditionGroups = [
  "time",
  "place",
  "formats_include",
  "formats_exclude",
  "extensions_include",
  "extensions_exclude",
] as const;

type CatalogGroup = `${CatalogField}_${"include" | "exclude"}`;
export type ConditionGroup = (typeof conditionGroups)[number] | CatalogGroup;
export type ConditionTools = {
  ids: Partial<Record<ConditionGroup, string>>;
  choices?: { id: string; label: string }[];
  formats: string[];
  max_formats: number;
  max_catalog_values?: number;
  min_year: number;
  max_year: number;
};

export type ConditionValue =
  | { group: "place"; area: string }
  | { group: "time"; start_year: number | null; end_year: number | null }
  | { group: "formats_include"; mode: "any" | "all"; values: string[] }
  | { group: "formats_exclude" | CatalogGroup; values: string[] };

export type ConditionEdit =
  | { op: "remove"; id: string }
  | { op: "update"; id: string; value: ConditionValue }
  | { op: "add"; value: ConditionValue }
  | { op: "choose"; id: string }
  | { op: "repeat" };

export type Reply = {
  condition_tools?: ConditionTools | null;
  interaction?: { answer: string; cards: string[] };
  trace?: TraceStatus;
  version: number;
  result: TurnResult;
  context_used: {
    reference_time?: string;
    reference_date: string;
    timezone: string;
  };
};

export type TurnSubmission = (
  { query: string; search_anyway?: string } | { edit: ConditionEdit }
) & {
  top_k: number;
  timezone: string;
  version: number;
  attempt: string | null;
};

type TurnResponse = { reply: unknown };
type UncommittedTurn = {
  uncommitted: true;
  neverAdmitted?: boolean;
  recoveryAttempt?: string;
  trace?: TraceStatus;
};
type TurnReconciliation =
  TurnResponse | { committedVersion: number } | UncommittedTurn;
type ReconcileTurn = (
  timeoutMs: number,
  turnFailure?: unknown,
) => Promise<TurnReconciliation>;

export function newTurnAttempt(): string {
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), (byte) =>
    byte.toString(16).padStart(2, "0"),
  ).join("");
}

function record(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function strings(value: unknown): value is string[] {
  return (
    Array.isArray(value) && value.every((item) => typeof item === "string")
  );
}

function formatCondition(value: unknown): boolean {
  return (
    value === null ||
    (record(value) &&
      Object.keys(value).length === 3 &&
      (value.mode === "any" || value.mode === "all") &&
      strings(value.include) &&
      strings(value.exclude) &&
      value.include.length + value.exclude.length > 0)
  );
}

// A reply without the field has no extension group.
function optionalGroup(value: unknown): boolean {
  return value === undefined || formatCondition(value);
}

function catalogLabel(value: unknown): value is string {
  return boundedText(value, 512) && value.length > 0;
}

function catalogConditions(value: Record<string, unknown>): boolean {
  return catalogFields.every((field) => {
    const group = value[field];
    if (group == null) return true;
    return (
      record(group) &&
      formatCondition(group) &&
      group.mode === "any" &&
      [group.include, group.exclude].every(
        (side) =>
          Array.isArray(side) && side.length <= 4 && side.every(catalogLabel),
      )
    );
  });
}

function facets(value: unknown, cardCount: number): boolean {
  return (
    record(value) &&
    Object.entries(value).every(
      ([field, options]) =>
        catalogFields.some((name) => name === field) &&
        Array.isArray(options) &&
        options.every(
          (option) =>
            record(option) &&
            catalogLabel(option.value) &&
            Number.isSafeInteger(option.count) &&
            Number(option.count) >= 0 &&
            Number(option.count) <= cardCount,
        ),
    )
  );
}

function conditionParts(value: unknown): boolean {
  return (
    record(value) &&
    Object.entries(value).every(
      ([field, label]) =>
        isConditionField(field) && (label === "match" || label === "unknown"),
    )
  );
}

function time(value: unknown): boolean {
  return (
    value === null ||
    (record(value) &&
      [value.start, value.end].every(
        (date) => date === null || typeof date === "string",
      ))
  );
}

function searchConditions(value: unknown): boolean {
  if (
    !record(value) ||
    (value.place !== null && !placeKey(value.place)) ||
    !formatCondition(value.formats) ||
    !optionalGroup(value.extensions) ||
    !catalogConditions(value)
  )
    return false;
  const range = value.time;
  return (
    range === null ||
    (record(range) &&
      time(range) &&
      range.field === "data_coverage" &&
      range.relation === "overlaps" &&
      range.endpoints === "inclusive")
  );
}

export function placeKey(value: unknown): value is string {
  return (
    isMapArea(value) ||
    (typeof value === "string" &&
      /^(?:region:(?:北部|中部|南部|東部|離島)|(?:near|prefer):[0-9]{5}(?:[0-9]{3})?|radius:[0-9]{1,3}\.[0-9]{7},[0-9]{1,2}\.[0-9]{7},[0-9]{1,3}\.[0-9]{6})$/.test(
        value,
      ))
  );
}

function state(value: unknown): boolean {
  return (
    record(value) &&
    typeof value.topic === "string" &&
    (value.place === undefined || placeKey(value.place)) &&
    time(value.time) &&
    formatCondition(value.formats) &&
    optionalGroup(value.extensions) &&
    catalogConditions(value) &&
    (value.unapplied_time == null ||
      (record(value.unapplied_time) &&
        value.unapplied_time.calendar === "lunar" &&
        typeof value.unapplied_time.text === "string"))
  );
}

function temporalCoverage(value: unknown): boolean {
  if (
    !record(value) ||
    ![value.start, value.end].every(
      (date) =>
        date === null ||
        (typeof date === "string" && date.length > 0 && date.length <= 128),
    ) ||
    ![undefined, "metadata", "title"].includes(value.source as string) ||
    (value.source === "title" && value.status !== "complete")
  )
    return false;
  switch (value.status) {
    case "complete":
      return value.start !== null && value.end !== null;
    case "partial":
      return (value.start === null) !== (value.end === null);
    case "absent":
      return value.start === null && value.end === null;
    case "invalid":
      return value.start !== null || value.end !== null;
    default:
      return false;
  }
}

function boundedText(value: unknown, maximum: number): value is string {
  return typeof value === "string" && Array.from(value).length <= maximum;
}

function cardPresentation(value: unknown): boolean {
  if (!record(value)) return false;
  const { summary, filename_years, missing_links, duplicate_key } = value;
  return (
    (summary === undefined ||
      (record(summary) &&
        typeof summary.source === "string" &&
        isSummarySource(summary.source) &&
        boundedText(summary.text, 320) &&
        !!summary.text)) &&
    (filename_years === undefined ||
      (Array.isArray(filename_years) &&
        filename_years.length <= 150 &&
        filename_years.every(
          (year, index) =>
            Number.isInteger(year) &&
            year >= 1950 &&
            year <= 2099 &&
            (index === 0 || year > filename_years[index - 1]),
        ))) &&
    (missing_links === undefined ||
      (Array.isArray(missing_links) &&
        missing_links.length <= 256 &&
        missing_links.every((name) => boundedText(name, 80) && !!name))) &&
    (duplicate_key === undefined ||
      (typeof duplicate_key === "string" &&
        /^[0-9a-f]{64}$/.test(duplicate_key)))
  );
}

function resourceContext(value: unknown): value is ResourceContext {
  if (
    !record(value) ||
    typeof value.resource_id !== "string" ||
    !/^[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}$/.test(value.resource_id) ||
    !boundedText(value.name, 160) ||
    !boundedText(value.url, 2048) ||
    !strings(value.columns) ||
    value.columns.length > 32 ||
    !value.columns.every(
      (column) => boundedText(column, 128) && column.trim(),
    ) ||
    value.columns.reduce(
      (length, column) => length + Array.from(column).length,
      0,
    ) > 2048 ||
    !boundedText(value.excerpt, 320)
  )
    return false;
  return (
    (value.format === "CSV" &&
      value.columns.length > 0 &&
      value.excerpt === "") ||
    (value.format === "PDF" &&
      value.columns.length === 0 &&
      !!value.excerpt.trim())
  );
}

function resourceContexts(value: unknown): boolean {
  if (
    !Array.isArray(value) ||
    value.length > 3 ||
    !value.every(resourceContext)
  )
    return false;
  return value.every(
    (entry, index) =>
      index === 0 || value[index - 1].resource_id < entry.resource_id,
  );
}

function resourceLinks(value: unknown, limit: number): boolean {
  return (
    Array.isArray(value) &&
    value.length <= limit &&
    value.every(
      (entry) =>
        record(entry) &&
        typeof entry.name === "string" &&
        typeof entry.format === "string" &&
        typeof entry.url === "string",
    )
  );
}

function card(value: unknown): boolean {
  return (
    record(value) &&
    ["dataset_id", "title", "url", "snippet", "organization_title"].every(
      (field) => typeof value[field] === "string",
    ) &&
    strings(value.resource_formats) &&
    temporalCoverage(value.temporal_coverage) &&
    (value.coverage_counties === undefined ||
      (strings(value.coverage_counties) &&
        value.coverage_counties.length <= 22 &&
        value.coverage_counties.every((code) => /^[0-9]{5}$/.test(code)))) &&
    (value.presentation === undefined ||
      cardPresentation(value.presentation)) &&
    (value.language === undefined || strings(value.language)) &&
    (value.inferred_language === undefined ||
      value.inferred_language === "zho" ||
      value.inferred_language === "eng") &&
    resourceContexts(value.resource_context) &&
    (value.matched_resources === undefined ||
      resourceLinks(value.matched_resources, 3)) &&
    ["match", "unknown", "not_checked"].includes(
      value.condition_status as string,
    ) &&
    conditionParts(value.condition_parts)
  );
}

function conditionCounts(value: unknown): boolean {
  return (
    record(value) &&
    ["match", "unknown", "outside", "not_checked"].every(
      (key) => Number.isSafeInteger(value[key]) && (value[key] as number) >= 0,
    )
  );
}

function result(value: unknown): boolean {
  return (
    record(value) &&
    [
      "ok",
      "rejected",
      "clarification_required",
      "unavailable",
      "degraded",
    ].includes(value.status as string) &&
    (value.status !== "degraded" || value.search !== null) &&
    typeof value.message === "string" &&
    state(value.state) &&
    record(value.timing_ms) &&
    (value.timing_ms.total === undefined ||
      (typeof value.timing_ms.total === "number" &&
        Number.isFinite(value.timing_ms.total))) &&
    (value.notices === undefined || strings(value.notices)) &&
    (value.applied_place_label === undefined ||
      typeof value.applied_place_label === "string") &&
    (value.followup_notice === undefined ||
      typeof value.followup_notice === "string") &&
    (value.catalog_sources === undefined ||
      resourceLinks(value.catalog_sources, 8)) &&
    (value.version_resource === undefined ||
      (record(value.version_resource) &&
        typeof value.version_resource.name === "string" &&
        typeof value.version_resource.date === "string" &&
        /^\d{4}-\d{2}-\d{2}$/.test(value.version_resource.date) &&
        typeof value.version_resource.url === "string")) &&
    (value.condition_warning === undefined ||
      typeof value.condition_warning === "string") &&
    (value.search_anyway === undefined ||
      (value.status === "rejected" &&
        value.search === null &&
        typeof value.search_anyway === "string" &&
        /^[0-9a-f]{64}$/.test(value.search_anyway))) &&
    (value.search === null ||
      (record(value.search) &&
        typeof value.timing_ms.total === "number" &&
        Number.isFinite(value.timing_ms.total) &&
        Array.isArray(value.search.cards) &&
        value.search.cards.every(card) &&
        (value.comparison_visible_count === undefined ||
          (Number.isInteger(value.comparison_visible_count) &&
            (value.comparison_visible_count as number) >= 1 &&
            (value.comparison_visible_count as number) <=
              value.search.cards.length)) &&
        (value.search.facets === undefined ||
          facets(value.search.facets, value.search.cards.length)) &&
        (value.search.relevant_count === null ||
          (Number.isInteger(value.search.relevant_count) &&
            (value.search.relevant_count as number) >= 0 &&
            (value.search.relevant_count as number) <=
              value.search.cards.length)) &&
        strings(value.search.warnings) &&
        (value.search.applied_conditions == null ||
          searchConditions(value.search.applied_conditions)) &&
        (value.search.condition_counts === undefined ||
          conditionCounts(value.search.condition_counts))))
  );
}

function tracePolicy(value: unknown): value is TracePolicy {
  return (
    record(value) &&
    typeof value.available === "boolean" &&
    (value.notice_version === "search-trace-v1" ||
      value.notice_version === "search-trace-v2" ||
      value.notice_version === "search-trace-v3") &&
    typeof value.retention_days === "number" &&
    Number.isFinite(value.retention_days) &&
    value.retention_days > 0 &&
    (value.deletion_contact === undefined ||
      (typeof value.deletion_contact === "string" &&
        /^[a-z0-9_.+-]+@[a-z0-9.-]+$/i.test(value.deletion_contact))) &&
    (value.unavailable_reason === undefined ||
      value.unavailable_reason === "unavailable" ||
      value.unavailable_reason === "deletion_contact_missing")
  );
}

function decodeTrace(value: unknown): TraceStatus {
  if (
    !record(value) ||
    !tracePolicy({ ...value, available: true }) ||
    typeof value.enabled !== "boolean" ||
    (value.test_session_id !== null &&
      (typeof value.test_session_id !== "string" ||
        !/^[a-f0-9]{32}$/.test(value.test_session_id))) ||
    (value.enabled && value.test_session_id === null) ||
    !CAPTURE_STATUSES.includes(value.capture_status as CaptureStatus) ||
    !["none", "pending", "complete", "unavailable"].includes(
      value.deletion_status as string,
    )
  )
    throw new Error("invalid_trace_response");
  return value as TraceStatus;
}

function optionalTrace(value: unknown): TraceStatus | undefined {
  if (!record(value) || value.trace === undefined) return undefined;
  return decodeTrace(value.trace);
}

export function decodeTraceReply(value: unknown): TraceStatus {
  const trace = optionalTrace(value);
  if (!trace) throw new Error("missing_trace_response");
  return trace;
}

// Check the values used by the UI before committing session state. Extra fields
// are intentionally accepted; this is not a copy of the backend's full schema.
export function decodeSession(value: unknown): Session {
  if (
    !record(value) ||
    typeof value.token !== "string" ||
    !/^[A-Za-z0-9_-]+$/.test(value.token) ||
    value.version !== 0 ||
    typeof value.expires_in !== "number" ||
    !Number.isFinite(value.expires_in) ||
    value.expires_in <= 0 ||
    value.expires_in * 1000 > 2_147_483_647 ||
    typeof value.max_turns !== "number" ||
    !Number.isSafeInteger(value.max_turns) ||
    value.max_turns < 1
  )
    throw new Error("invalid_session_response");
  optionalTrace(value);
  return value as Session;
}

function conditionId(value: unknown): boolean {
  return typeof value === "string" && /^[0-9a-f]{64}$/.test(value);
}

function conditionTools(value: unknown): boolean {
  return (
    record(value) &&
    record(value.ids) &&
    Object.entries(value.ids).every(
      ([group, id]) =>
        (conditionGroups.some((candidate) => group === candidate) ||
          catalogFields.some(
            (field) =>
              group === field + "_include" || group === field + "_exclude",
          )) &&
        conditionId(id),
    ) &&
    (value.choices === undefined ||
      (Array.isArray(value.choices) &&
        value.choices.length <= 4 &&
        value.choices.every(
          (choice) =>
            record(choice) &&
            conditionId(choice.id) &&
            typeof choice.label === "string",
        ))) &&
    strings(value.formats) &&
    typeof value.max_formats === "number" &&
    Number.isInteger(value.max_formats) &&
    value.max_formats > 0 &&
    value.max_formats <= value.formats.length &&
    (value.max_catalog_values === undefined ||
      value.max_catalog_values === 4) &&
    typeof value.min_year === "number" &&
    typeof value.max_year === "number" &&
    Number.isInteger(value.min_year) &&
    Number.isInteger(value.max_year) &&
    value.min_year > 0 &&
    value.max_year >= value.min_year &&
    value.max_year - value.min_year <= 500
  );
}

export function decodeReply(value: unknown, session: Session): Reply {
  if (
    !record(value) ||
    value.version !== session.version + 1 ||
    value.version > session.max_turns ||
    !record(value.context_used) ||
    typeof value.context_used.reference_date !== "string" ||
    typeof value.context_used.timezone !== "string" ||
    !result(value.result) ||
    (value.condition_tools != null && !conditionTools(value.condition_tools))
  )
    throw new Error("invalid_turn_response");
  optionalTrace(value);
  const { interaction, ...reply } = value;
  if (
    record(interaction) &&
    interactionProof(interaction.answer) &&
    Array.isArray(interaction.cards) &&
    interaction.cards.length ===
      ((reply as Reply).result.search?.cards.length ?? 0) &&
    interaction.cards.every(interactionProof)
  )
    return { ...reply, interaction } as Reply;
  return reply as Reply;
}

function interactionProof(value: unknown): value is string {
  return typeof value === "string" && /^[0-9a-f]{32}$/.test(value);
}

export type InteractionAction =
  | { action: "helpful" | "not_helpful" }
  | {
      action: "not_relevant" | "result_click";
      dataset_id: string;
      rank: number;
    };

export type ReportInteraction = (action: InteractionAction) => Promise<void>;

export async function reportInteraction(
  action: InteractionAction,
  token: string,
  version: number,
  proofs: NonNullable<Reply["interaction"]>,
): Promise<void> {
  const proof =
    "rank" in action ? proofs.cards[action.rank - 1] : proofs.answer;
  await request(
    "/api/interactions",
    { ...action, version, proof },
    token,
    "POST",
    5_000,
  );
}

export function overviewSources(search: TurnResult["search"]): number {
  return search?.relevant_count
    ? Math.min(search.relevant_count, OVERVIEW_DATASETS)
    : 0;
}

function overviewSentence(value: unknown, cited: number): boolean {
  return (
    record(value) &&
    Object.keys(value).length === 2 &&
    boundedText(value.text, 200) &&
    value.text.trim().length > 0 &&
    Array.isArray(value.sources) &&
    value.sources.length >= 1 &&
    value.sources.length <= 3 &&
    value.sources.every(
      (source, index, all) =>
        Number.isInteger(source) &&
        source >= 1 &&
        source <= cited &&
        (index === 0 || source > all[index - 1]),
    )
  );
}

export function decodeOverview(
  value: unknown,
  version: number,
  cited: number,
): Overview {
  if (
    !record(value) ||
    value.version !== version ||
    !record(value.overview) ||
    (value.overview.status !== "ok" && value.overview.status !== "none") ||
    !Array.isArray(value.overview.sentences) ||
    value.overview.sentences.length > 3 ||
    (value.overview.status === "ok") !== value.overview.sentences.length > 0 ||
    !value.overview.sentences.every((sentence) =>
      overviewSentence(sentence, cited),
    )
  )
    throw new Error("invalid_overview_response");
  return value.overview as Overview;
}

function siteNotice(value: unknown): value is SiteNotice {
  return (
    record(value) &&
    (value.kind === "scheduled" || value.kind === "degraded") &&
    boundedText(value.text, 120) &&
    value.text.trim().length > 0 &&
    typeof value.start === "string" &&
    typeof value.end === "string" &&
    Date.parse(value.start) < Date.parse(value.end)
  );
}

function decodeAccess(value: unknown): Access {
  if (
    !record(value) ||
    (value.mode !== "private" && value.mode !== "anonymous") ||
    !record(value.principal) ||
    value.can_search !== true ||
    !record(value.limits) ||
    (value.trace_policy !== undefined && !tracePolicy(value.trace_policy))
  )
    throw new Error("invalid_access_response");

  // An older BFF sends both fields as null. Remove this fallback in the next
  // breaking release.
  if (
    ("login_url" in value || "logout_url" in value) &&
    (value.login_url !== null || value.logout_url !== null)
  )
    throw new Error("invalid_access_response");

  const { principal, limits } = value;
  const valid =
    value.mode === "private"
      ? principal.kind === "private" &&
        principal.id === null &&
        limits.turns === null &&
        limits.window_seconds === null
      : typeof principal.id === "string" &&
        /^[a-f0-9]{64}$/.test(principal.id) &&
        Number.isSafeInteger(limits.turns) &&
        (limits.turns as number) > 0 &&
        Number.isSafeInteger(limits.window_seconds) &&
        (limits.window_seconds as number) >= 60 &&
        principal.kind === "guest";
  if (!valid) throw new Error("invalid_access_response");
  const { site_notice, ...access } = value;
  return (
    siteNotice(site_notice) ? { ...access, site_notice } : access
  ) as Access;
}

export class ApiError extends Error {
  constructor(
    public status: number,
    public code: string,
    public retryAfterSeconds?: number,
    public trace?: TraceStatus,
    public hasErrorCode = true,
    public maintenanceUntil?: number,
  ) {
    super(code);
  }
}

export function isPublicEntryMaintenance(error: unknown): boolean {
  return (
    error instanceof ApiError &&
    error.status === 503 &&
    error.code === "public_entry_maintenance"
  );
}

export function maintenanceMessage(error: unknown): LocalizedText {
  const until = error instanceof ApiError ? error.maintenanceUntil : undefined;
  return (m, locale) => {
    if (until === undefined || until <= Date.now()) return m.maintenance;
    const time = new Intl.DateTimeFormat(locale, {
      hour: "2-digit",
      minute: "2-digit",
      hourCycle: "h23",
    }).format(until);
    return m.maintenanceUntil(time);
  };
}

export function isVerificationRequired(error: unknown): boolean {
  return (
    error instanceof ApiError &&
    error.status === 403 &&
    error.code === "challenge_required"
  );
}

export type SearchErrorPolicy = {
  recovery: "reset" | "retry";
  message: LocalizedText;
};

function anonymousQuotaMessage(
  code: string,
  windowSeconds: number | null,
): LocalizedText | undefined {
  switch (code) {
    case "guest_quota_exceeded":
      return (m) => m.guestQuota(windowSeconds === 3600);
    case "pool_quota_exceeded":
      return (m) => m.networkQuota;
    case "global_quota_exceeded":
      return (m) => m.siteQuota;
  }
}

// Recovery describes the user's next step once any automatic retries ended.
export function classifySearchError(
  error: unknown,
  access: Access | null = null,
): SearchErrorPolicy {
  if (error instanceof ApiError) {
    if (isAttemptCapacity(error))
      return {
        recovery: "retry",
        message: (m) => m.retryTrackingExhausted,
      };
    if (isVerificationRequired(error))
      return {
        recovery: "retry",
        message: (m) => m.verificationRetryLater,
      };

    const anonymousMessage = anonymousQuotaMessage(
      error.code,
      access?.limits.window_seconds ?? null,
    );
    if (error.status === 429 && anonymousMessage)
      return {
        recovery: "retry",
        message: (m, locale) =>
          localize(anonymousMessage, m, locale) +
          (error.retryAfterSeconds === undefined
            ? m.retryLaterSuffix
            : m.retryHint(error.retryAfterSeconds)),
      };
    switch (error.status) {
      case 401:
      case 409:
      case 410:
        return {
          recovery: "reset",
          message: (m) => m.searchOutOfSync,
        };
      case 429:
        if (error.code === "quota_exceeded")
          return {
            recovery: "retry",
            message: (m) =>
              m.searchQuota + m.retryHint(error.retryAfterSeconds),
          };
        if (error.code === "session_capacity")
          return {
            recovery: "retry",
            message: (m) => m.searchCapacity,
          };
        if (error.code === "rate_limited")
          return {
            recovery: "retry",
            message: (m) => m.rateLimit + m.retryHint(error.retryAfterSeconds),
          };
        return {
          recovery: "retry",
          message: (m) => m.searchBusy,
        };
      case 422:
        if (error.code === "invalid_search_anyway")
          return {
            recovery: "retry",
            message: (m) => m.searchAnywayExpired,
          };
        if (error.code === "invalid_condition_id")
          return {
            recovery: "reset",
            message: (m) => m.conditionExpired,
          };
        if (error.code === "invalid_condition_edit")
          return {
            recovery: "retry",
            message: (m) => m.invalidCondition,
          };
        return {
          recovery: "retry",
          message: (m) => m.invalidQuery,
        };
      case 502:
      case 503:
      case 504:
        if (isPublicEntryMaintenance(error))
          return {
            recovery: "retry",
            message: maintenanceMessage(error),
          };
        if (error.code === "session_store_unavailable")
          return {
            recovery: "reset",
            message: (m) => m.sessionStoreUnavailable,
          };
        return {
          recovery: "retry",
          message: (m) => m.searchUnavailable,
        };
    }
  }
  return {
    recovery: "reset",
    message: (m) => m.searchDisconnected,
  };
}

// A busy refusal means the service did not admit the request. The public
// entrance returns the quota it counted for that reply.
export const BUSY_RETRY_ATTEMPTS = 3;
const BUSY_RETRY_MAX_SECONDS = 15;
const BUSY_RETRY_BUDGET_MS = 60_000;
const BUSY_HINT_MAX_SECONDS = 60;

type BusyWait = {
  kind: "busy";
  seconds: number;
  retry: number;
  attempts: number;
};
export type TurnWait = BusyWait | { kind: "reconnect" };

function withJitter(delayMs: number, maxExtraMs = Infinity): number {
  return (
    delayMs + Math.floor(Math.random() * Math.min(delayMs / 4, 500, maxExtraMs))
  );
}

function wait(delayMs: number, signal?: AbortSignal): Promise<void> {
  signal?.throwIfAborted();
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => {
      signal?.removeEventListener("abort", abort);
      resolve();
    }, delayMs);
    function abort() {
      clearTimeout(timer);
      reject(signal?.reason);
    }
    signal?.addEventListener("abort", abort, { once: true });
  });
}

/** Whole seconds a `busy` refusal suggests waiting, or null for others. */
export function busyRetryAfter(error: unknown): number | null {
  if (
    !(error instanceof ApiError) ||
    error.status !== 429 ||
    error.code !== "busy"
  )
    return null;
  return Math.min(
    Math.max(error.retryAfterSeconds ?? 2, 1),
    BUSY_HINT_MAX_SECONDS,
  );
}

/**
 * Send, and while the reply is `busy`, wait its hint and send again, at most
 * `attempts` more times. Resolves null when `isCurrent` turns false during a
 * wait; the caller's search was reset or expired, so the reply would belong
 * to nobody.
 */
export async function retryWhileBusy<T>(
  send: () => Promise<T>,
  isCurrent: () => boolean,
  attempts: number,
  onWait: (wait: BusyWait | null) => void = () => {},
  budgetMs = BUSY_RETRY_BUDGET_MS,
  getRetryAfter = busyRetryAfter,
  signal?: AbortSignal,
): Promise<T | null> {
  const deadline = performance.now() + budgetMs;
  for (let retries = 0; ; retries++) {
    try {
      return await send();
    } catch (error) {
      const hint = getRetryAfter(error);
      if (hint === null || retries >= attempts || !isCurrent()) throw error;
      const baseMs = Math.min(hint, BUSY_RETRY_MAX_SECONDS) * 1000;
      const slackMs = deadline - performance.now() - baseMs;
      if (slackMs <= 0) throw error;
      // Leave room for timer delivery when the server's hint barely fits.
      const delayMs = withJitter(baseMs, slackMs / 2);
      onWait({
        kind: "busy",
        seconds: Math.round(delayMs / 1000),
        retry: retries + 1,
        attempts,
      });
      await wait(delayMs, signal);
      onWait(null);
      if (!isCurrent()) return null;
      if (performance.now() >= deadline) throw error;
    }
  }
}

function retryAfter(response: Response, error: unknown): number | undefined {
  const value = response.headers.get("Retry-After");
  if (value) {
    const seconds = /^\d+(?:\.\d+)?$/.test(value)
      ? Number(value)
      : (Date.parse(value) - Date.now()) / 1000;
    if (Number.isFinite(seconds) && seconds >= 0) return Math.ceil(seconds);
  }
  if (
    record(error) &&
    typeof error.retry_after_seconds === "number" &&
    Number.isSafeInteger(error.retry_after_seconds) &&
    error.retry_after_seconds >= 0
  )
    return error.retry_after_seconds;
  // A response can contain several APISIX rule counters. Wait for all of the
  // advertised windows rather than assuming the last header is the rejected one.
  const resets: number[] = [];
  response.headers.forEach((entry, name) => {
    if (
      /^x-(?:[\w-]+-)?ratelimit-reset$/i.test(name) &&
      /^\d+(?:\.\d+)?$/.test(entry)
    ) {
      const seconds = Number(entry);
      if (Number.isFinite(seconds)) resets.push(seconds);
    }
  });
  return resets.length ? Math.ceil(Math.max(...resets)) : undefined;
}

async function fetchApi(
  path: string,
  body: unknown,
  token: string | undefined,
  method: string,
  timeoutMs: number,
  headers?: Record<string, string>,
  signal?: AbortSignal,
): Promise<Response> {
  const timeout = AbortSignal.timeout(timeoutMs);
  const response = await fetch(path, {
    method,
    credentials: "same-origin",
    cache: "no-store",
    redirect: "error",
    headers: {
      ...headers,
      ...(body !== undefined ? { "Content-Type": "application/json" } : {}),
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
    },
    ...(body !== undefined ? { body: JSON.stringify(body) } : {}),
    signal: signal ? AbortSignal.any([signal, timeout]) : timeout,
  });
  if (!response.ok) {
    const value: unknown = await response.json().catch(() => null);
    const error = record(value) ? value.error : undefined;
    const code = record(error) ? error.code : undefined;
    const hasErrorCode = typeof code === "string";
    const retryDate = response.headers.get("Retry-After") ?? "";
    const until =
      response.status === 503 &&
      code === "public_entry_maintenance" &&
      /^[A-Z][a-z]{2}, /.test(retryDate)
        ? Date.parse(retryDate)
        : NaN;
    throw new ApiError(
      response.status,
      hasErrorCode ? code : "unavailable",
      retryAfter(response, error),
      optionalTrace(value),
      hasErrorCode,
      Number.isFinite(until) ? until : undefined,
    );
  }
  return response;
}

export async function request<T>(
  path: string,
  body?: unknown,
  token?: string,
  method = "POST",
  timeoutMs = 135_000,
  signal?: AbortSignal,
): Promise<T> {
  const response = await fetchApi(
    path,
    body,
    token,
    method,
    timeoutMs,
    undefined,
    signal,
  );
  if (response.status === 204) return null as T;
  return response.json() as Promise<T>;
}

export async function requestAccess(): Promise<Access> {
  const response = await fetchApi(
    "/api/access",
    undefined,
    undefined,
    "GET",
    10_000,
    {
      Accept: "application/json; depositar-access=3",
      "X-Depositar-Access-Version": "3",
    },
  );
  return decodeAccess(await response.json());
}

export async function requestTracePolicy(): Promise<TracePolicy> {
  const value = await request<unknown>(
    "/trace-policy.json",
    undefined,
    undefined,
    "GET",
    10_000,
  );
  if (!tracePolicy(value)) throw new Error("invalid_trace_policy");
  return value;
}

async function readTurn(response: Response): Promise<TurnResponse> {
  const reply: unknown = await response.json();
  const tools = response.headers.get("X-Search-Condition-Tools");
  return {
    reply:
      tools && record(reply)
        ? { ...reply, condition_tools: JSON.parse(tools) as unknown }
        : reply,
  };
}

async function readReconciliation(
  response: Response,
  version: number,
  attempt: string | null,
  protectedAttempt: boolean,
): Promise<TurnReconciliation> {
  if (response.status === 204) {
    // The v2 ledger cannot establish admission of a legacy POST.
    const neverAdmitted =
      protectedAttempt &&
      response.headers.get("X-Search-Turn-Status") === "not_admitted";
    return {
      uncommitted: true,
      neverAdmitted,
      recoveryAttempt: neverAdmitted ? undefined : (attempt ?? undefined),
    };
  }
  const turn = await readTurn(response);
  if (record(turn.reply) && turn.reply.status === "failed")
    return { uncommitted: true, trace: optionalTrace(turn.reply) };
  if (record(turn.reply) && turn.reply.status === "committed") {
    if (turn.reply.version !== version + 1)
      throw new Error("invalid_committed_version");
    return { committedVersion: turn.reply.version };
  }
  return turn;
}

function mayHaveCommitted(error: unknown): boolean {
  return (
    !(error instanceof ApiError) ||
    isLookupInterruption(error) ||
    error.code === "attempt_failed" ||
    error.code === "session_busy" ||
    error.code === "session_changed"
  );
}

function isSwitchFailure(error: unknown): boolean {
  if (error instanceof TypeError) return true;
  return (
    error instanceof ApiError &&
    ((error.status === 502 &&
      (!error.hasErrorCode || error.code === "bad_gateway")) ||
      (error.status === 503 && !error.hasErrorCode))
  );
}

function isLookupInterruption(error: unknown): boolean {
  return (
    isSwitchFailure(error) ||
    (error instanceof DOMException && error.name === "TimeoutError") ||
    (error instanceof ApiError &&
      error.status === 504 &&
      (!error.hasErrorCode || error.code === "gateway_timeout"))
  );
}

function isSessionChanged(error: unknown): boolean {
  return (
    error instanceof ApiError &&
    error.status === 409 &&
    error.code === "session_changed"
  );
}

const SWITCH_RETRY_BUDGET_MS = 10_000;
const SWITCH_RETRY_INITIAL_MS = 500;
const SWITCH_RETRY_MAX_MS = 2_000;
const TURN_TIMEOUT_MS = 135_000;
const TURN_LOOKUP_TIMEOUT_MS = 10_000;
export const MAX_LOOKUP_ATTEMPTS = 4;

function rejectsAttemptProtocol(error: unknown): boolean {
  return (
    error instanceof ApiError &&
    error.status === 422 &&
    error.code === "invalid_request"
  );
}

function isAttemptCapacity(error: unknown): boolean {
  return (
    error instanceof ApiError &&
    error.status === 409 &&
    error.code === "attempt_capacity"
  );
}

async function reconcileWhileBusy(
  reconcile: ReconcileTurn,
  isCurrent: () => boolean,
  onWait: (wait: TurnWait | null) => void,
  turnFailure?: unknown,
  pending = false,
  signal?: AbortSignal,
): Promise<TurnReconciliation | null> {
  // A disconnected worker can still hold the 150-second Redis write lease.
  try {
    return await retryWhileBusy(
      () => reconcile(TURN_LOOKUP_TIMEOUT_MS, turnFailure),
      isCurrent,
      80,
      onWait,
      160_000,
      (error) => {
        const hint = busyRetryAfter(error);
        if (hint !== null) pending = true;
        return hint ?? (pending && isLookupInterruption(error) ? 2 : null);
      },
      signal,
    );
  } catch (error) {
    throw new Error("turn_reconciliation_failed", { cause: error });
  }
}

async function retryInterruptedTurn(
  resend: (() => Promise<TurnResponse>) | null,
  reconcile: ReconcileTurn,
  isCurrent: () => boolean,
  onWait: (wait: TurnWait | null) => void,
  failure: unknown,
  signal?: AbortSignal,
): Promise<TurnReconciliation | null> {
  let deadline = performance.now() + SWITCH_RETRY_BUDGET_MS;
  const remaining = () => Math.max(0, Math.ceil(deadline - performance.now()));
  let backoffMs = SWITCH_RETRY_INITIAL_MS;
  let turnFailure = failure;
  let pending = false;

  while (isCurrent() && remaining() > 0) {
    const hint = Math.min(busyRetryAfter(failure) ?? 0, BUSY_RETRY_MAX_SECONDS);
    const delayMs = withJitter(Math.max(backoffMs, hint * 1000));
    const canResend = resend !== null && delayMs < remaining();
    // Keep time for a final read if the next backoff would use the budget.
    await wait(
      canResend ? delayMs : Math.min(delayMs, remaining() / 2),
      signal,
    );
    if (!isCurrent() || remaining() === 0) break;
    backoffMs = Math.min(backoffMs * 2, SWITCH_RETRY_MAX_MS);

    let checked: TurnReconciliation;
    try {
      checked = await reconcile(TURN_LOOKUP_TIMEOUT_MS);
    } catch (error) {
      failure = error;
      if (busyRetryAfter(error) !== null) pending = true;
      else if (!isLookupInterruption(error)) {
        pending = false;
        break;
      }
      if (delayMs >= remaining()) break;
      continue;
    }
    if (!isCurrent()) return null;
    if (!("uncommitted" in checked)) return checked;
    if (!canResend || !checked.neverAdmitted || remaining() === 0)
      return {
        ...checked,
        trace:
          checked.trace ??
          (turnFailure instanceof ApiError ? turnFailure.trace : undefined),
      };

    onWait(null);
    pending = false;
    const started = performance.now();
    try {
      return await resend();
    } catch (error) {
      if (!isCurrent()) return null;
      if (!isSwitchFailure(error) && busyRetryAfter(error) === null) {
        if (rejectsAttemptProtocol(error) || mayHaveCommitted(error))
          return reconcileWhileBusy(
            reconcile,
            isCurrent,
            onWait,
            error,
            false,
            signal,
          );
        throw error;
      }
      // The search uses its normal timeout. Charge only reconnection time.
      deadline += performance.now() - started;
      turnFailure = failure = error;
      onWait({ kind: "reconnect" });
    }
  }
  if (!isCurrent()) return null;
  if (pending) {
    onWait(null);
    return reconcileWhileBusy(
      reconcile,
      isCurrent,
      onWait,
      undefined,
      pending,
      signal,
    );
  }
  if (
    failure instanceof ApiError &&
    failure.code === "session_store_unavailable"
  )
    throw failure;
  throw new Error("turn_reconciliation_failed", { cause: turnFailure });
}

export async function sendTurn(
  submission: TurnSubmission,
  token: string,
  isCurrent: () => boolean,
  onWait: (wait: TurnWait | null) => void,
  recoveryAttempts: readonly string[] = [],
  busyRetries = BUSY_RETRY_ATTEMPTS,
  signal?: AbortSignal,
): Promise<TurnReconciliation | null> {
  const { attempt: firstAttempt, ...body } = submission;
  let attempt = firstAttempt;
  let protectedAttempt = attempt !== null;
  const headers = (id: string | null, protect = false) =>
    id
      ? { "X-Search-Turn": `${protect ? "v2:" : ""}${body.version}:${id}` }
      : undefined;
  const send = async (protect: boolean) =>
    readTurn(
      await fetchApi(
        "/api/turn",
        body,
        token,
        "POST",
        TURN_TIMEOUT_MS,
        headers(attempt, protect),
        signal,
      ),
    );
  const sendLegacy = () => {
    protectedAttempt = false;
    return send(false);
  };
  const lookup = async (timeoutMs: number, ids: readonly (string | null)[]) =>
    readReconciliation(
      await fetchApi(
        "/api/session",
        undefined,
        token,
        "GET",
        timeoutMs,
        ids[0] === null
          ? undefined
          : {
              "X-Search-Turn": ids
                .map((id) => `${body.version}:${id}`)
                .join(","),
            },
        signal,
      ),
      body.version,
      ids[0],
      ids[0] === attempt && protectedAttempt,
    );
  const reconcile: ReconcileTurn = async (timeoutMs, turnFailure) => {
    // After a retry conflicts, start with the earlier attempts that can still
    // commit. A 409 on lookup means that attempt doesn't own the saved result.
    const prior = recoveryAttempts.slice(1 - MAX_LOOKUP_ATTEMPTS);
    const candidates = [
      ...new Set(
        isSessionChanged(turnFailure)
          ? [...prior, attempt]
          : [attempt, ...prior],
      ),
    ];
    try {
      return await lookup(timeoutMs, candidates);
    } catch (error) {
      if (candidates.length === 1 || !rejectsAttemptProtocol(error))
        throw error;
    }
    // Older BFFs reject a list in the single-attempt header.
    const [first, ...fallbacks] = candidates;
    const started = performance.now();
    let id = first;
    let remaining = timeoutMs;
    for (const fallback of fallbacks) {
      try {
        return await lookup(remaining, [id]);
      } catch (error) {
        remaining = Math.ceil(timeoutMs - (performance.now() - started));
        if (!isSessionChanged(error) || remaining <= 0) throw error;
        id = fallback;
      }
    }
    return lookup(remaining, [id]);
  };
  try {
    let first = true;
    return await retryWhileBusy(
      async () => {
        if (!first && attempt !== null) attempt = newTurnAttempt();
        first = false;
        protectedAttempt = attempt !== null;
        try {
          return await send(protectedAttempt);
        } catch (error) {
          // An older release rejects the v2 header before running the turn.
          if (
            !protectedAttempt ||
            !rejectsAttemptProtocol(error) ||
            !isCurrent()
          )
            throw error;
          return sendLegacy();
        }
      },
      isCurrent,
      busyRetries,
      onWait,
      undefined,
      undefined,
      signal,
    ).catch((error) => {
      if (
        !protectedAttempt ||
        attempt !== firstAttempt ||
        !isAttemptCapacity(error) ||
        !isCurrent()
      )
        throw error;
      // Admission was refused. This manual submission gets one legacy POST.
      return sendLegacy();
    });
  } catch (error) {
    if (!isCurrent()) return null;
    if (attempt === null) throw error;
    if (isSwitchFailure(error)) {
      onWait({ kind: "reconnect" });
      try {
        return await retryInterruptedTurn(
          protectedAttempt ? () => send(true) : null,
          reconcile,
          isCurrent,
          onWait,
          error,
          signal,
        );
      } finally {
        onWait(null);
      }
    }
    if (!mayHaveCommitted(error)) throw error;
    return reconcileWhileBusy(
      reconcile,
      isCurrent,
      onWait,
      error,
      false,
      signal,
    );
  }
}

export function safeDatasetUrl(value: string): string | undefined {
  try {
    const url = new URL(value);
    if (
      url.protocol === "https:" &&
      url.hostname === "data.depositar.io" &&
      !url.username &&
      !url.password &&
      !url.port &&
      url.pathname.startsWith("/dataset/")
    )
      return url.href;
  } catch {
    /* invalid data is displayed as text only */
  }
  return undefined;
}
