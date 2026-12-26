import type { Page } from "@playwright/test";

import type { Access } from "../src/api/endpoints";
import type {
  PublicSession,
  PublicTurnReply,
} from "../src/generated/public-types";

export const privateAccess: Access = {
  mode: "private",
  principal: { kind: "private", id: null },
  access_verified: true,
  limits: { turns: null, window_seconds: null },
};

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
  await page.getByRole("textbox", { name: "搜尋或追問" }).fill("河川水質");
  await page.getByRole("button", { name: "送出搜尋" }).click();
}

// The search keeps its live region mounted between messages.
export function activeAlert(page: Page) {
  return page.getByRole("alert").filter({ hasText: /\S/ });
}
