import { expect, test } from "@playwright/test";

import { activeAlert, anonymousAccess, pauseClock } from "./access-fixture";
import { composerReady, submit } from "./ask";
import { serveAccess } from "./fixture-replies";
import { observeRequests, reconnect } from "./late-reply";

test.describe.configure({ mode: "parallel" });

const failure = {
  status: 503,
  json: { error: { code: "session_store_unavailable" } },
};

for (const visitor of ["member", "guest"] as const)
  for (const when of ["before", "after"] as const)
    test(`a ${visitor} keeps the search if the store fails ${when} it`, async ({
      page,
    }) => {
      let posts = 0;
      let isDown = false;
      const tokens = new Set<string>();
      await pauseClock(page);
      const reads = await observeRequests(page, "GET", "/api/session");
      if (visitor === "guest") await serveAccess(page, anonymousAccess);
      await page.route("**/api/session", (route) => {
        if (route.request().method() !== "GET" || !isDown)
          return route.continue();
        isDown = false;
        return route.fulfill(failure);
      });
      await page.route("**/api/turn", async (route) => {
        tokens.add(route.request().headers().authorization);
        if (++posts > 1) return route.continue();
        if (when === "after") await route.fetch();
        isDown = true;
        return route.fulfill(failure);
      });
      await page.goto("/");
      await submit(page, "氣候資料");
      await reconnect(page, 625);
      await reads.advance([2500]);
      if (visitor === "guest" && when === "before") {
        await expect(activeAlert(page)).toContainText(
          "網站沒有收到你的問題，請再送出一次",
        );
        // Each question counts for a guest, so the page never repeats one.
        expect(posts).toBe(1);
        await page.getByRole("button", { name: "送出搜尋" }).click();
      }
      await expect(page.locator(".results")).toHaveCount(1);
      await composerReady(page);
      await expect(activeAlert(page)).toHaveCount(0);
      expect(posts).toBe(when === "before" ? 2 : 1);
      expect(tokens.size).toBe(1);
    });
