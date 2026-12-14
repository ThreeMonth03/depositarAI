import type { Page } from "@playwright/test";
import { join } from "node:path";

// The PR base advances as changes land. Screenshot tests wait for the fixture
// to render and reserve feature-specific assertions for the head bundle.
export async function serveBaseline(
  page: Page,
  baseURL: string,
  bundle: string,
) {
  const origin = new URL(baseURL).origin;
  await page.route(
    (url) => url.origin === origin && url.pathname === "/",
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
