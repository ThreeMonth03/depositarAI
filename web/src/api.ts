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
export type ConditionField = "time" | "formats" | "extensions";
export type ConditionPart = "match" | "unknown";
export type SearchState = {
  topic: string;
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
export type ResourceContext = {
  resource_id: string;
  name: string;
  format: "CSV" | "PDF";
  url: string;
  columns: string[];
  excerpt: string;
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
  resource_context: ResourceContext[];
  condition_status: "match" | "unknown" | "not_checked";
  // One label per checked condition; which one is still unconfirmed.
  condition_parts: Partial<Record<ConditionField, ConditionPart>>;
  metadata_modified?: string;
};
export type SearchConditions = {
  time: {
    start: string | null;
    end: string | null;
    field: "data_coverage";
    relation: "overlaps";
    endpoints: "inclusive";
  } | null;
  place: null;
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
  reason: string;
  revision: string;
  timing_ms: Record<string, number>;
  notices?: string[];
  condition_warning?: string;
  search: null | {
    cards: Card[];
    filter_scope: "none" | "index_prefilter";
    warnings: string[];
    catalog_manifest_sha256: string;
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
export const OVERVIEW_DATASETS = 5;
export type OverviewSentence = { text: string; sources: number[] };
export type Overview = {
  status: "ok" | "none";
  sentences: OverviewSentence[];
};
export type TracePolicy = {
  available: boolean;
  notice_version: "search-trace-v1" | "search-trace-v2" | "search-trace-v3";
  retention_days: number;
};
export const CAPTURE_STATUSES = [
  "disabled",
  "ready",
  "queued",
  "captured",
  "oversize",
  "queue_full",
  "session_limit",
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
  revision: string;
};
export type Access = {
  trace_policy?: TracePolicy;
  mode: "private" | "anonymous";
  principal: { kind: "private" | "guest"; id: string | null };
  can_search: true;
  limits: { turns: number | null; window_seconds: number | null };
};
const conditionGroups = [
  "time",
  "formats_include",
  "formats_exclude",
  "extensions_include",
  "extensions_exclude",
] as const;

export type ConditionGroup = (typeof conditionGroups)[number];
export type ConditionTools = {
  ids: Partial<Record<ConditionGroup, string>>;
  choices?: { id: string; label: string }[];
  formats: string[];
  max_formats: number;
  min_year: number;
  max_year: number;
};

export type ConditionValue =
  | { group: "time"; start_year: number | null; end_year: number | null }
  | { group: "formats_include"; mode: "any" | "all"; values: string[] }
  | { group: "formats_exclude"; values: string[] };

export type ConditionEdit =
  | { op: "remove"; id: string }
  | { op: "update"; id: string; value: ConditionValue }
  | { op: "add"; value: ConditionValue }
  | { op: "choose"; id: string };

export type Reply = {
  condition_tools?: ConditionTools | null;
  trace?: TraceStatus;
  version: number;
  result: TurnResult;
  context_used: {
    reference_time?: string;
    reference_date: string;
    timezone: string;
  };
};

export type TurnSubmission = ({ query: string } | { edit: ConditionEdit }) & {
  top_k: number;
  timezone: string;
  version: number;
  attempt: string | null;
};

type TurnResponse = { reply: unknown; revision: string | null };
type TurnReconciliation =
  TurnResponse | { committedVersion: number } | "uncommitted";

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

function conditionParts(value: unknown): boolean {
  return (
    record(value) &&
    Object.entries(value).every(
      ([field, label]) =>
        (field === "time" || field === "formats" || field === "extensions") &&
        (label === "match" || label === "unknown"),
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
    value.place !== null ||
    !formatCondition(value.formats) ||
    !optionalGroup(value.extensions)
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

function state(value: unknown): boolean {
  return (
    record(value) &&
    typeof value.topic === "string" &&
    time(value.time) &&
    formatCondition(value.formats) &&
    optionalGroup(value.extensions) &&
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

function card(value: unknown): boolean {
  return (
    record(value) &&
    ["dataset_id", "title", "url", "snippet", "organization_title"].every(
      (field) => typeof value[field] === "string",
    ) &&
    strings(value.resource_formats) &&
    temporalCoverage(value.temporal_coverage) &&
    resourceContexts(value.resource_context) &&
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
    typeof value.revision === "string" &&
    state(value.state) &&
    record(value.timing_ms) &&
    Object.values(value.timing_ms).every(
      (timing) => typeof timing === "number" && Number.isFinite(timing),
    ) &&
    (value.notices === undefined || strings(value.notices)) &&
    (value.condition_warning === undefined ||
      typeof value.condition_warning === "string") &&
    (value.search === null ||
      (record(value.search) &&
        typeof value.timing_ms.total === "number" &&
        Number.isFinite(value.timing_ms.total) &&
        Array.isArray(value.search.cards) &&
        value.search.cards.every(card) &&
        (value.search.relevant_count === null ||
          (Number.isInteger(value.search.relevant_count) &&
            (value.search.relevant_count as number) >= 0 &&
            (value.search.relevant_count as number) <=
              value.search.cards.length)) &&
        strings(value.search.warnings) &&
        (value.search.applied_conditions == null ||
          searchConditions(value.search.applied_conditions)) &&
        (value.search.condition_counts === undefined ||
          conditionCounts(value.search.condition_counts)) &&
        typeof value.search.catalog_manifest_sha256 === "string"))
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
    value.retention_days > 0
  );
}

export function decodeTrace(value: unknown): TraceStatus {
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
    typeof value.revision !== "string" ||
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
        conditionGroups.some((candidate) => group === candidate) &&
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
  return value as Reply;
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

export function decodeAccess(value: unknown): Access {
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
  return value as Access;
}

export class ApiError extends Error {
  constructor(
    public status: number,
    public code: string,
    public retryAfterSeconds?: number,
    public trace?: TraceStatus,
    public hasErrorCode = true,
  ) {
    super(code);
  }
}

export const PUBLIC_ENTRY_MAINTENANCE_MESSAGE = "搜尋服務維護中，請稍後再試。";

export function isPublicEntryMaintenance(error: unknown): boolean {
  return (
    error instanceof ApiError &&
    error.status === 503 &&
    error.code === "public_entry_maintenance"
  );
}

export type SearchErrorPolicy = {
  recovery: "reset" | "retry";
  message: string;
  action?: "verify";
};

function retryHint(seconds: number | undefined): string {
  if (seconds === undefined) return "";
  if (seconds < 60) return `請約 ${Math.ceil(seconds)} 秒後再試。`;
  if (seconds < 3600) return `請約 ${Math.ceil(seconds / 60)} 分鐘後再試。`;
  return `請約 ${Math.ceil(seconds / 3600)} 小時後再試。`;
}

function anonymousQuotaMessage(
  code: string,
  windowSeconds: number | null,
): string | undefined {
  const period = windowSeconds === 3600 ? "本小時" : "目前時段";
  return {
    guest_quota_exceeded: `${period}的搜尋次數已用完，`,
    pool_quota_exceeded:
      "你所在網路共用的搜尋次數已用完，同一網路（例如同一學校或公司）的訪客共用這個額度。",
    global_quota_exceeded: "目前全站的搜尋次數已用完，所有訪客共用這個上限。",
  }[code];
}

// Recovery describes the user's next step once any automatic retries ended.
export function classifySearchError(
  error: unknown,
  access: Access | null = null,
): SearchErrorPolicy {
  if (error instanceof ApiError) {
    if (error.code === "challenge_required")
      return {
        recovery: "retry",
        message: "請先完成瀏覽器驗證，再回來送出搜尋。原有搜尋條件未修改。",
        action: "verify",
      };

    const anonymousMessage = anonymousQuotaMessage(
      error.code,
      access?.limits.window_seconds ?? null,
    );
    if (error.status === 429 && anonymousMessage)
      return {
        recovery: "retry",
        message:
          anonymousMessage +
          (retryHint(error.retryAfterSeconds) || "請稍後再試。"),
      };
    switch (error.status) {
      case 401:
      case 409:
      case 410:
        return {
          recovery: "reset",
          message: "搜尋已到期或狀態不同步，請開始新搜尋。",
        };
      case 429:
        if (error.code === "quota_exceeded")
          return {
            recovery: "retry",
            message:
              "目前 AI 搜尋額度已用完，請稍後再試。你仍可探索 depositar 的公開資料。" +
              retryHint(error.retryAfterSeconds),
          };
        if (error.code === "session_capacity")
          return {
            recovery: "retry",
            message: "目前搜尋連線已滿，請稍後再試。",
          };
        if (error.code === "rate_limited")
          return {
            recovery: "retry",
            message:
              "送出搜尋的頻率較高，請稍候再試。" +
              retryHint(error.retryAfterSeconds),
          };
        return {
          recovery: "retry",
          message: "服務正在處理其他搜尋。這次沒有修改條件，請稍後再送出。",
        };
      case 422:
        if (error.code === "invalid_condition_id")
          return {
            recovery: "reset",
            message: "條件已變更或失效，請開始新搜尋。",
          };
        if (error.code === "invalid_condition_edit")
          return {
            recovery: "retry",
            message: "無法套用這組條件。請重新選擇年份或格式。",
          };
        return {
          recovery: "retry",
          message: "輸入格式無法處理，請調整問題後再試。",
        };
      case 503:
        if (isPublicEntryMaintenance(error))
          return {
            recovery: "retry",
            message: PUBLIC_ENTRY_MAINTENANCE_MESSAGE,
          };
        if (error.code === "session_store_unavailable")
          return {
            recovery: "reset",
            message:
              "搜尋對話暫時無法確認。請在服務恢復後開始新搜尋。原有對話暫時保留。",
          };
        return {
          recovery: "retry",
          message: "搜尋服務暫時無法使用。條件未修改，請稍後再試。",
        };
    }
  }
  return {
    recovery: "reset",
    message: "連線中斷，無法確認本輪狀態。請開始新搜尋，避免沿用錯誤條件。",
  };
}

// Only `busy` is retried: the service did not admit the request, so sending it
// again cannot repeat a turn, and a public entrance returns the quota it
// counted for a busy reply. Searches and overviews therefore retry in every
// access mode. Retries stay few and stop after a minute.
export const BUSY_RETRY_ATTEMPTS = 3;
const BUSY_RETRY_MAX_SECONDS = 15;
const BUSY_RETRY_BUDGET_MS = 60_000;
const BUSY_HINT_MAX_SECONDS = 60;

export type BusyWait = { seconds: number; retry: number; attempts: number };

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

/** Seconds to wait before retrying a request refused as busy, or null. */
function busyRetrySeconds(
  error: unknown,
  retries: number,
  attempts: number,
  elapsedMs: number,
  budgetMs: number,
): number | null {
  const hint = busyRetryAfter(error);
  if (hint === null || retries >= attempts) return null;
  const seconds = Math.min(hint, BUSY_RETRY_MAX_SECONDS);
  return elapsedMs + seconds * 1000 > budgetMs ? null : seconds;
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
): Promise<T | null> {
  const started = performance.now();
  for (let retries = 0; ; retries++) {
    try {
      return await send();
    } catch (error) {
      const seconds = busyRetrySeconds(
        error,
        retries,
        attempts,
        performance.now() - started,
        budgetMs,
      );
      if (seconds === null || !isCurrent()) throw error;
      onWait({ seconds, retry: retries + 1, attempts });
      await new Promise((resolve) => setTimeout(resolve, seconds * 1000));
      onWait(null);
      if (!isCurrent()) return null;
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
): Promise<Response> {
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
    signal: AbortSignal.timeout(timeoutMs),
  });
  if (!response.ok) {
    const value = await response.json().catch(() => null);
    const code = value?.error?.code;
    const hasErrorCode = typeof code === "string";
    throw new ApiError(
      response.status,
      hasErrorCode ? code : "unavailable",
      retryAfter(response, value?.error),
      optionalTrace(value),
      hasErrorCode,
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
): Promise<T> {
  const response = await fetchApi(path, body, token, method, timeoutMs);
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
    { "X-Depositar-Access-Version": "3" },
  );
  return decodeAccess(await response.json());
}

async function readTurn(response: Response): Promise<TurnResponse> {
  const reply: unknown = await response.json();
  const tools = response.headers.get("X-Search-Condition-Tools");
  return {
    reply:
      tools && record(reply)
        ? { ...reply, condition_tools: JSON.parse(tools) }
        : reply,
    revision: response.headers.get("X-BFF-Revision"),
  };
}

async function readReconciliation(
  response: Response,
  version: number,
): Promise<TurnReconciliation> {
  if (response.status === 204) return "uncommitted";
  const turn = await readTurn(response);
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
    (!error.hasErrorCode && [502, 503, 504].includes(error.status)) ||
    error.code === "session_busy" ||
    error.code === "session_changed"
  );
}

export async function sendTurn(
  submission: TurnSubmission,
  token: string,
  isCurrent: () => boolean,
  onWait: (wait: BusyWait | null) => void,
): Promise<TurnReconciliation | null> {
  const { attempt, ...body } = submission;
  const headers = attempt
    ? { "X-Search-Turn": `${body.version}:${attempt}` }
    : undefined;
  try {
    return await retryWhileBusy(
      async () =>
        readTurn(
          await fetchApi("/api/turn", body, token, "POST", 135_000, headers),
        ),
      isCurrent,
      BUSY_RETRY_ATTEMPTS,
      onWait,
    );
  } catch (error) {
    if (!isCurrent()) return null;
    if (!headers || !mayHaveCommitted(error)) throw error;
    // A disconnected worker can still hold the 150-second Redis write lease.
    // Poll just the read while the store reports a turn in flight.
    try {
      return await retryWhileBusy(
        async () => {
          const response = await fetchApi(
            "/api/session",
            undefined,
            token,
            "GET",
            10_000,
            headers,
          );
          return readReconciliation(response, body.version);
        },
        isCurrent,
        80,
        onWait,
        160_000,
      );
    } catch {
      throw new Error("turn_reconciliation_failed");
    }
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
