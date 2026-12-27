import { expect, test } from "@playwright/test";

import { anonymousAccess, newSession, rejectedReply } from "./access-fixture";
import { composerReady, searchEnded } from "./ask";
import { advance, fixture, reply, search } from "./english-fixture";

for (const action of ["send", "replace", "draft"] as const)
  test(`a first check and its return keep the visitor's choice (${action})`, async ({
    page,
  }) => {
    const first = Promise.withResolvers<void>();
    const second = Promise.withResolvers<void>();
    let verified = false;
    await page.route("**/verify", (route) => {
      verified = true;
      return route.fulfill({ status: 302, headers: { Location: "/" } });
    });
    const turns: string[] = [];
    await page.route("**/api/access", async (route) => {
      if (!verified) {
        await first.promise;
        return route.fulfill({
          status: 403,
          json: { error: { code: "challenge_required" } },
        });
      }
      await second.promise;
      return route.fulfill({ json: anonymousAccess });
    });
    await page.route("**/api/session", (route) =>
      route.fulfill({ json: newSession }),
    );
    await page.route("**/api/turn", (route) => {
      turns.push(route.request().postDataJSON().query);
      return route.fulfill({ json: rejectedReply });
    });
    await page.goto("/");
    const box = page.getByRole("search").getByRole("textbox");
    await box.fill("河川");
    if (action !== "draft") await box.press("Enter");
    const returned = page.waitForRequest("**/api/access");
    first.resolve();
    await returned;
    await expect(page).toHaveURL(/\/$/);
    await expect(page.locator(".access-status")).toBeVisible();
    const question = action === "replace" ? "鳥類" : "河川";
    if (action !== "send") {
      await box.fill(question);
      await box.press("Enter");
    }
    second.resolve();
    await expect(page.locator(".assistant")).toContainText("測試搜尋回覆");
    await expect(box).toHaveValue(action === "replace" ? "河川" : "");
    expect(turns).toEqual([question]);
  });

test("typing while reading earlier results keeps the scroll position", async ({
  page,
}) => {
  const gate = Promise.withResolvers<void>();
  await fixture(page, async (route) => {
    if (route.request().postDataJSON().version) await gate.promise;
    return reply(route);
  });
  await page.goto("/?lang=en");
  await search(page);
  await expect(page.locator(".overview-text")).toBeVisible();
  await searchEnded(page, 1);
  await search(page, "More stations");
  const stop = page.getByRole("button", { name: "Stop waiting" });
  await expect(stop).toBeInViewport();
  const box = advance(page);
  await box.focus();
  await page.evaluate(() => window.scrollTo(0, 100));
  await expect.poll(() => page.evaluate(() => scrollY)).toBe(100);
  await box.press("R");
  await expect(box).toHaveValue("R");
  await expect(page.locator(".composer-area")).toHaveCSS("position", "sticky");
  expect(await page.evaluate(() => scrollY)).toBe(100);
  gate.resolve();
});

test("the next draft can start before the first session opens", async ({
  page,
}) => {
  const gate = Promise.withResolvers<void>();
  await fixture(page, (route) => reply(route));
  await page.route("**/api/session", async (route) => {
    await gate.promise;
    return route.fallback();
  });
  await page.goto("/?lang=en");
  await search(page);
  await expect(page.locator(".search-progress")).toBeVisible();
  await expect(advance(page)).toBeEditable();
  await advance(page).fill("Next");
  gate.resolve();
  await composerReady(page);
  await expect(advance(page)).toHaveValue("Next");
});

test("the last answer keeps the next draft for a new search", async ({
  page,
}) => {
  const gate = Promise.withResolvers<void>();
  const turns: unknown[] = [];
  await fixture(page, async (route) => {
    turns.push(route.request().postDataJSON());
    await gate.promise;
    return reply(route);
  });
  await page.route("**/api/session", (route) => {
    if (route.request().method() !== "POST") return route.fallback();
    return route.fulfill({
      json: { token: "last", version: 0, expires_in: 1800, max_turns: 1 },
    });
  });
  await page.goto("/?lang=en");
  await search(page);
  await expect(page.locator(".search-progress")).toBeVisible();
  const box = advance(page);
  await box.fill("What about lake levels?");
  gate.resolve();
  await expect(box).toBeDisabled();
  await expect(page.locator(".results")).toBeVisible();
  const name = "Start a new search and keep your question";
  await page.getByRole("button", { name }).click();
  await expect(box).toBeEnabled();
  await expect(box).toHaveValue("What about lake levels?");
  expect(turns).toHaveLength(1);
});
