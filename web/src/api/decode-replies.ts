// Check the replies of the website before the page uses them.
import limits from "../generated/limits";
import type {
  PublicOverview as Overview,
  PublicTraceStatus as TraceStatus,
  PublicTurnReply as Reply,
  PublicTurnResult as TurnResult,
} from "../generated/public-types";
import {
  isPublicOverviewReply,
  isPublicSessionStatus,
  isPublicTurnReply,
} from "../generated/public-validators.mjs";
import type { Locale } from "../locale";
import { catalogFields, type ResourceContext, type Session } from "./endpoints";
import { InvalidTurnResponse, isRecord } from "./errors";

export function inDistress(result?: TurnResult): boolean {
  return (
    !!result && "code" in result.message && result.message.code === "distress"
  );
}

export function overviewSources(search: TurnResult["search"]): number {
  if (search?.warnings.includes("condition_filter_unavailable")) return 0;
  return search?.relevant_count ?? 0;
}

export function decodeTraceReply(value: unknown): TraceStatus {
  if (!isPublicSessionStatus(value) || !value.trace)
    throw new Error("invalid_trace_response");
  return value.trace;
}

// A restart of the website ends a shared search. Nothing is recorded any more,
// but the answer can't tell whether the record is deleted.
export function decodeResetReply(
  value: unknown,
  known: TraceStatus,
): TraceStatus {
  if (!isPublicSessionStatus(value) || value.trace !== null)
    return decodeTraceReply(value);
  return known.deletion_status === "complete"
    ? known
    : { ...known, enabled: false, deletion_status: "unavailable" };
}

export function decodeReply(
  value: unknown,
  session: Session,
  id?: string,
): Reply {
  if (!isRecord(value)) throw new InvalidTurnResponse(id);
  const { interaction, ...body } = value;
  if (
    !isPublicTurnReply(body) ||
    // The page goes on as if a message of distress had not been sent.
    body.version !== session.version + (inDistress(body.result) ? 0 : 1) ||
    body.version > session.max_turns ||
    !validResult(body.result) ||
    !validTools(body.condition_editor)
  )
    throw new InvalidTurnResponse(id);
  return withInteraction(body, interaction);
}

/** Keep what a report about a card needs only if it fits these cards. */
function withInteraction(body: Reply, interaction: unknown): Reply {
  const full = { ...body, interaction };
  return isPublicTurnReply(full) &&
    full.interaction?.cards.length === (body.result.search?.cards.length ?? 0)
    ? full
    : body;
}

function validResult(result: TurnResult): boolean {
  const { search, status, comparison_visible_count, search_anyway } = result;
  if (search_anyway && (status !== "rejected" || search !== null)) return false;
  if (search === null)
    return status !== "degraded" && result.result_note === undefined;
  return (
    result.timing_ms.total !== undefined &&
    validCards(search, comparison_visible_count) &&
    [result.state, search.applied_conditions, search.parsed_conditions].every(
      (conditions) =>
        [
          conditions?.formats,
          conditions?.extensions,
          ...catalogFields.map((field) => conditions?.[field]),
        ].every(
          (group) => !group || group.include.length + group.exclude.length > 0,
        ),
    )
  );
}

function validCards(
  { cards, relevant_count, facets }: NonNullable<TurnResult["search"]>,
  compared?: number,
): boolean {
  const count = cards.length;
  return (
    cards.every(validCardMetadata) &&
    (relevant_count === null || relevant_count <= count) &&
    (compared === undefined || compared <= count) &&
    catalogFields.every(
      (field) =>
        facets?.[field]?.every((option) => option.count <= count) ?? true,
    )
  );
}

function increasing(values: number[], maximum = Infinity) {
  return values.every(
    (value, i) => value <= maximum && (i === 0 || value > values[i - 1]),
  );
}

function validLayout(resource: ResourceContext) {
  if (resource.format !== "CSV" || !resource.csv_layout) return true;
  const layout = resource.csv_layout;
  const { positions, column_count, separator, encoding, header_line } = layout;
  return (
    (separator === null) === (column_count === 1) &&
    (!layout.certain ||
      (header_line <= 64 &&
        separator !== null &&
        encoding !== "cp950" &&
        encoding !== "utf-32")) &&
    positions.length === resource.columns.length &&
    increasing(positions, column_count)
  );
}

function validColumnMatches(resource: ResourceContext) {
  if (resource.format !== "CSV" || !resource.matching_columns) return true;
  return increasing(resource.matching_columns, resource.columns.length - 1);
}

function validCardMetadata(
  card: NonNullable<TurnResult["search"]>["cards"][number],
): boolean {
  const years = card.presentation?.filename_years;
  const { start, end, source, status } = card.temporal_coverage;
  const count = Number(start !== null) + Number(end !== null);
  const validCoverage =
    status === "invalid"
      ? count > 0
      : count === { absent: 0, partial: 1, complete: 2 }[status];
  return (
    validCoverage &&
    (source !== "title" || status === "complete") &&
    (!years || increasing(years)) &&
    card.resource_context.every(
      (resource, index, all) =>
        validLayout(resource) &&
        validColumnMatches(resource) &&
        (index === 0 || all[index - 1].resource_id < resource.resource_id) &&
        resource.columns.reduce(
          (length, column) => length + Array.from(column).length,
          0,
        ) <= limits.columnCharacters,
    )
  );
}

function validTools(tools: Reply["condition_editor"]): boolean {
  return (
    !tools ||
    (tools.max_formats <= tools.formats.length &&
      tools.min_year <= tools.max_year &&
      tools.max_year - tools.min_year <= 500)
  );
}

export function decodeOverview(
  value: unknown,
  version: number,
  cited: number,
  locale: Locale,
): Overview & { locale: Locale } {
  if (
    !isPublicOverviewReply(value) ||
    value.version !== version ||
    (value.overview.status === "ok") !== value.overview.sentences.length > 0 ||
    !value.overview.sentences.every(
      ({ sources, field, resource_id }) =>
        (field === undefined || sources.length === 1) &&
        (resource_id === undefined ||
          field === "filename" ||
          field === "column" ||
          field === "excerpt") &&
        increasing(sources, cited),
    )
  )
    throw new Error("invalid_overview_response");
  return {
    ...value.overview,
    locale: value.overview.output_language ?? locale,
  };
}
