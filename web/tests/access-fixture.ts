import type { Page } from "@playwright/test";
import { expect } from "@playwright/test";

import type { Access } from "../src/api/endpoints";
import type {
  PublicSession,
  PublicTurnReply,
} from "../src/generated/public-types";
import { submit } from "./ask";

/** The fake clock hides how the page was opened, and so every reload. */
export async function installClock(page: Page, time: Date) {
  await page.addInitScript(() => {
    const opened = performance.getEntriesByType("navigation");
    let clock = performance;
    Object.defineProperty(window, "performance", {
      get: () => clock,
      set: (fake: Performance) => {
        clock = Object.assign(fake, { getEntriesByType: () => opened });
      },
    });
  });
  await page.clock.install({ time });
}

export async function pauseClock(page: Page, start = new Date()) {
  await installClock(page, start);
  await page.clock.pauseAt(start.getTime() + 1000);
}

/** A page that asks again does so after about a second. */
export async function passTimeToAskAgain(page: Page) {
  for (let second = 0; second < 5; second++) await page.clock.runFor(1000);
}

/** Advance each one-second busy retry only after the page shows its hint. */
export async function exhaustRetries(page: Page) {
  for (let attempt = 1; attempt <= 3; attempt++) {
    const hint = page.locator(".progress-hint");
    await expect(hint).toContainText(new RegExp(`${attempt}(?:／| of )3`));
    await page.clock.runFor(1000 + 250 * 2 ** (attempt - 1));
  }
}

export const privateAccess: Access = {
  mode: "private",
  principal: { kind: "private", id: null },
  access_verified: true,
  limits: { turns: null, window_seconds: null },
};

export function catalogAccess(enabled: boolean): Access {
  return {
    ...privateAccess,
    trace_policy: {
      available: false,
      consent_version: "search-trace-v3",
      retention_days: 3,
      features: {
        ai_summary: true,
        catalog_file: enabled,
        public_entry: false,
        sharing: false,
      },
    },
  };
}

export const anonymousAccess: Access = {
  mode: "anonymous",
  principal: { kind: "guest", id: "c".repeat(64) },
  access_verified: true,
  limits: { turns: 20, window_seconds: 3600 },
};

export const newSession = {
  token: "test-search-session-token",
  version: 0,
  expires_in: 1800,
  max_turns: 20,
} satisfies PublicSession;

/** The answer about a search that the site no longer has. */
export const expiredSession = {
  status: 410,
  json: { error: { code: "session_expired" } },
};

/** Let the site say that a search is over when the page asks. */
export async function expireWhenDue(page: Page) {
  await page.route("**/api/session", (route) =>
    route.request().method() === "GET"
      ? route.fulfill(expiredSession)
      : route.fallback(),
  );
}

export const rejectedReply = {
  version: 1,
  context_used: { reference_date: "2026-10-14", timezone: "Asia/Taipei" },
  result: {
    status: "rejected",
    message: { text: "測試搜尋回覆" },
    state: { topic: "", time: null, formats: null },
    timing_ms: {},
    search: null,
  },
} satisfies PublicTurnReply;

export async function submitRivers(page: Page) {
  await submit(page, "河川水質");
}

// The search keeps its live region mounted between messages.
export function activeAlert(page: Page) {
  return page.getByRole("alert").filter({ hasText: /\S/ });
}
