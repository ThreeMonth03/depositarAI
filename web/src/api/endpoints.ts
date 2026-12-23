import choices from "../generated/choices";
import type {
  PublicAccess as Access,
  PublicCard,
  PublicSession,
  PublicTracePolicy as TracePolicy,
  PublicTurnReply as Reply,
} from "../generated/public-types";
import {
  isPublicAccess,
  isPublicTracePolicy,
} from "../generated/public-validators.mjs";
import { isMapArea } from "../map-area";
import { fetchApi, request } from "./http";

export type {
  PublicAccess as Access,
  CaptureStatus,
  PublicCard as Card,
  PublicFacets as CatalogFacets,
  PublicConditionSet as ConditionSet,
  PublicConditionTools as ConditionTools,
  ValueGroup as ExtensionCondition,
  ValueGroup as FormatCondition,
  InferredLanguage,
  PublicOverview as Overview,
  PublicOverviewSentence as OverviewSentence,
  PublicTurnReply as Reply,
  PublicResourceLink as ResourceLink,
  PublicConditions as SearchConditions,
  PublicState as SearchState,
  PublicSiteNotice as SiteNotice,
  PublicCoverage as TemporalCoverage,
  PublicTracePolicy as TracePolicy,
  PublicTraceStatus as TraceStatus,
  PublicTurnResult as TurnResult,
} from "../generated/public-types";

export type CatalogField = keyof typeof choices.en.catalogNames;
export const catalogFields = Object.keys(
  choices.en.catalogNames,
) as CatalogField[];
export type ConditionField =
  "time" | "place" | "formats" | "extensions" | CatalogField;

export function isConditionField(value: string): value is ConditionField {
  return ["time", "place", "formats", "extensions", ...catalogFields].includes(
    value,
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
  const access: unknown = await response.json();
  if (!isPublicAccess(access) || !validAccessIdentity(access)) {
    throw new Error("invalid_access_response");
  }
  const { site_notice, ...identity } = access;
  return site_notice &&
    Date.parse(site_notice.start) < Date.parse(site_notice.end)
    ? access
    : identity;
}

export async function requestTracePolicy(): Promise<TracePolicy> {
  const value = await request<unknown>(
    "/trace-policy.json",
    undefined,
    undefined,
    "GET",
    10_000,
  );
  if (!isPublicTracePolicy(value)) throw new Error("invalid_trace_policy");
  return value;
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

function validAccessIdentity(access: Access): boolean {
  const { principal, limits } = access;
  return access.mode === "private"
    ? principal.kind === "private" &&
        principal.id === null &&
        limits.turns === null &&
        limits.window_seconds === null
    : principal.kind === "guest" &&
        principal.id !== null &&
        limits.turns !== null &&
        limits.window_seconds !== null;
}

export type Session = Omit<PublicSession, "version"> & { version: number };

export type ResourceContext = PublicCard["resource_context"][number];
