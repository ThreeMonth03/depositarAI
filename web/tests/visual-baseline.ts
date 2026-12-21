import { join } from "node:path";

import type { APIResponse, Page, Route } from "@playwright/test";

import type { PublicTurnReply } from "../src/generated/public-types";

const legacyBundle = new WeakSet<Page>();

// The PR base advances as changes land. Screenshot tests wait for the fixture
// to render and reserve feature-specific assertions for the head bundle.
export async function serveBaseline(
  page: Page,
  baseURL: string,
  bundle: string,
  appPaths = ["/"],
) {
  if (process.env.DEPOSITAR_VISUAL_BASE_LEGACY_REPLY === "1")
    legacyBundle.add(page);
  const origin = new URL(baseURL).origin;
  await page.route(
    (url) => url.origin === origin && appPaths.includes(url.pathname),
    (route) => route.fulfill({ path: join(bundle, "index.html") }),
  );
  await page.route(
    (url) => url.origin === origin && /^\/assets\/[\w.-]+$/.test(url.pathname),
    (route) =>
      route.fulfill({
        path: join(bundle, new URL(route.request().url()).pathname),
      }),
  );
}

/** Adapt fixture responses for archived bundles with the legacy contract. */
export function turnFixture(
  route: Route,
  reply: PublicTurnReply,
  response?: APIResponse,
) {
  const headers = response?.headers() ?? {};
  delete headers["content-length"];
  if (!legacyBundle.has(route.request().frame().page()))
    return route.fulfill({ response, headers, json: reply });
  const { condition_tools, result, ...turn } = reply;
  return route.fulfill({
    response,
    headers: {
      ...headers,
      ...(condition_tools && {
        "x-search-condition-tools": JSON.stringify(condition_tools),
      }),
    },
    json: {
      ...turn,
      result: {
        ...result,
        message: result.message.text ?? "",
        notices: result.notices?.map((notice) => notice.text ?? ""),
        followup_notice: result.followup_notice?.text,
        condition_warning: result.condition_warning?.text,
      },
    },
  });
}
