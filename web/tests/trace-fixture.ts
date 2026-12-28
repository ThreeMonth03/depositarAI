import type { Page, Request, Route } from "@playwright/test";
import { expect } from "@playwright/test";

import type { TracePolicy, TraceStatus } from "../src/api/endpoints";
import type {
  PublicSession,
  PublicTurnReply,
} from "../src/generated/public-types";
import { privateAccess } from "./access-fixture";

export const noticeVersion = "search-trace-v4";

/** The records of a site that lets its visitors share a search. */
export const tracePolicy = {
  available: true,
  consent_version: "search-trace-v3",
  consent_versions: ["search-trace-v3", noticeVersion],
  retention_days: 3,
} satisfies TracePolicy;

export function status(enabled = false): TraceStatus {
  return {
    enabled,
    shared_search_id: enabled ? "a".repeat(32) : null,
    consent_version: noticeVersion,
    retention_days: 3,
    capture_status: enabled ? "queued" : "disabled",
    deletion_status: "none",
  };
}

export async function installTrace(
  page: Page,
  operator: { name: string; email: string },
) {
  const state = {
    access: privateAccess,
    available: true,
    versions: tracePolicy.consent_versions as TracePolicy["consent_versions"],
    unavailableReason: undefined as TracePolicy["unavailable_reason"],
    features: undefined as TracePolicy["features"],
    operator,
    storeDown: "",
    expires: 1800,
    trace: status(),
    deletion: "complete" as TraceStatus["deletion_status"],
    failDelete: false,
    failWithdraw: false,
    sessionLost: false,
    oldServer: false,
    failTurn: false,
    limitCapture: false,
    ignoreChoice: false,
    holdTurn: null as Promise<void> | null,
    holdDelete: null as Promise<void> | null,
    holdGet: null as Promise<void> | null,
    getStatuses: [] as string[],
    failGet: false,
    gets: [] as string[],
    sessionBodies: [] as Record<string, unknown>[],
    turns: [] as { query: string; version: number }[],
    patches: [] as { body: unknown; authorization: string }[],
    deletes: 0,
  };
  const policy = (): TracePolicy => ({
    ...tracePolicy,
    available: state.available,
    consent_versions: state.versions,
    operator: state.operator,
    unavailable_reason: state.unavailableReason,
    features: state.features,
  });
  await page.route("**/trace-policy.json", (route) =>
    route.fulfill({ json: policy() }),
  );
  await page.route("**/api/access", (route) =>
    route.fulfill({
      json: {
        ...state.access,
        trace_policy: policy(),
      },
    }),
  );
  await page.route("**/api/session", (route) => {
    switch (route.request().method()) {
      case "POST":
        return open(route);
      case "GET":
        return read(route);
      case "PATCH":
        return withdraw(route);
      case "DELETE":
        return reset(route);
      default:
        return route.abort();
    }
  });
  // An earlier session keeps its own record. state.trace is the newest one.
  const records = new Map<string, TraceStatus>();
  const bearer = () => `Bearer synthetic-session-${state.sessionBodies.length}`;
  function open(route: Route) {
    const request = route.request();
    const body = request.postDataJSON();
    state.sessionBodies.push(body);
    if (state.oldServer && body.capture)
      return route.fulfill({
        status: 422,
        json: { error: { code: "invalid_request" } },
      });
    if (state.storeDown)
      return route.fulfill({
        status: 503,
        json: {
          error: { code: state.storeDown },
          ...(body.capture && {
            trace: { ...status(), capture_status: "unavailable" },
          }),
        },
      });
    state.sessionLost = false;
    const isChosen = body.capture === true && !state.limitCapture;
    state.trace = status(isChosen !== state.ignoreChoice);
    records.set(bearer(), state.trace);
    return route.fulfill({
      json: {
        token: `synthetic-session-${state.sessionBodies.length}`,
        version: 0,
        expires_in: state.expires,
        max_turns: 20,
        trace:
          body.capture === true && state.limitCapture
            ? { ...state.trace, capture_status: "network_limit" }
            : state.trace,
      } satisfies PublicSession,
    });
  }
  async function read(route: Route) {
    const request = route.request();
    state.gets.push(request.headers().authorization);
    const trace = {
      ...state.trace,
      capture_status: state.getStatuses.shift() ?? state.trace.capture_status,
    };
    const hold = state.holdGet;
    state.holdGet = null;
    if (hold) await hold;
    if (state.failGet)
      return route.fulfill({
        status: 503,
        json: { error: { code: "unavailable" } },
      });
    return route.fulfill({ json: { trace } });
  }
  function revoke(request: Request): TraceStatus {
    const session = request.headers().authorization;
    const isNewest = session === bearer();
    const trace = {
      ...((!isNewest && records.get(session)) || state.trace),
      enabled: false,
      capture_status: "revoked" as const,
      deletion_status: state.deletion,
    };
    if (isNewest) state.trace = trace;
    return trace;
  }

  function withdraw(route: Route) {
    const request = route.request();
    state.patches.push({
      body: request.postDataJSON(),
      authorization: request.headers().authorization,
    });
    if (state.sessionLost)
      return route.fulfill({
        status: 410,
        json: { error: { code: "session_expired" } },
      });
    if (state.failWithdraw)
      return route.fulfill({
        status: 503,
        json: { error: { code: "unavailable" } },
      });
    return route.fulfill({ json: { trace: revoke(request) } });
  }
  async function reset(route: Route) {
    state.deletes++;
    if (state.holdDelete) await state.holdDelete;
    if (state.sessionLost)
      return route.fulfill({ json: { status: "cleared", trace: null } });
    if (state.failDelete)
      return route.fulfill({
        status: 503,
        json: { error: { code: "unavailable" } },
      });
    return route.fulfill({
      json: { status: "cleared", trace: revoke(route.request()) },
    });
  }
  await page.route("**/api/turn", async (route) => {
    const request = route.request();
    const { query, version } = request.postDataJSON();
    state.turns.push({ query, version });
    const trace = { ...state.trace };
    const hold = state.holdTurn;
    state.holdTurn = null;
    if (hold) await hold;
    if (state.failTurn)
      return route.fulfill({
        status: 503,
        json: { error: { code: "upstream_unavailable" }, trace },
      });
    return route.fulfill({
      json: {
        version: version + 1,
        context_used: {
          reference_date: "2026-11-12",
          timezone: "Asia/Taipei",
        },
        result: {
          status: "rejected",
          message: { text: "合成搜尋回覆" },
          state: { topic: "", time: null, formats: null },
          timing_ms: {},
          search: null,
        },
        trace,
      } satisfies PublicTurnReply,
    });
  });
  return state;
}

export function installAPI(page: Page) {
  const operator = { name: "Example Operator", email: "privacy@example.test" };
  return installTrace(page, operator);
}

export async function submit(page: Page, text = "氣候資料") {
  await page.getByRole("textbox", { name: "搜尋或追問" }).fill(text);
  await page.getByRole("button", { name: "送出搜尋" }).click();
}

export async function shareSearch(page: Page) {
  await page.goto("/");
  await openTrace(page);
  await choice(page).check();
  await submit(page);
  await openTrace(page);
  await expect(completedReplies(page)).toHaveCount(1);
}

export const completedReplies = (page: Page) =>
  page.locator(".assistant").filter({ hasText: "合成搜尋回覆" });

export const choice = (page: Page) =>
  page.getByRole("checkbox", { name: "我已了解，並同意提供這次搜尋的紀錄" });

export const traceDisclosure = (page: Page) =>
  page.locator(".trace-choice > summary");

export const openTrace = (page: Page) =>
  page.locator(".trace-choice:not([open]) > summary").click();
