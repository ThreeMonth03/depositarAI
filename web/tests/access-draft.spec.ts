import type { Page } from "@playwright/test";
import { expect, test } from "@playwright/test";

import { anonymousAccess, newSession, rejectedReply } from "./access-fixture";
import { composerReady, newSearch, searchEnded } from "./ask";
import { advance, fixture, reply, search } from "./english-fixture";
import { sendAccess } from "./fixture-replies";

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
      return sendAccess(route, anonymousAccess);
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

const savedKey = "depositar.verification.query";

/** Type into the box after the page asked for the next one. Playwright can't
 * reach a page whose navigation waits, so the page does it by itself.
 */
async function typeWhileLeaving(page: Page, text: string) {
  await page.addInitScript(
    ([typed, key]) => {
      localStorage.setItem("test.saved", sessionStorage.getItem(key) ?? "");
      window.addEventListener("beforeunload", () => {
        const body = sessionStorage.getItem(key);
        setTimeout(() => {
          const box = document.querySelector("textarea");
          Reflect.set(HTMLTextAreaElement.prototype, "value", typed, box);
          box?.dispatchEvent(new Event("input", { bubbles: true }));
          setTimeout(() => void fetch("/typed", { method: "POST", body }), 100);
        }, 100);
      });
    },
    [text, savedKey],
  );
}

for (const [name, before, sent, typed] of [
  ["an empty box", "", false, "河川"],
  ["a draft", "河川", false, "河川水質"],
  ["a cleared draft", "河川", false, ""],
  ["a waiting question", "河川", true, "鳥類"],
] as const)
  test(`text typed while the page leaves for the check stays (${name})`, async ({
    page,
  }) => {
    const first = Promise.withResolvers<void>();
    const line = Promise.withResolvers<string | null>();
    let verified = false;
    await page.route("**/typed", (route) => {
      line.resolve(route.request().postData());
      return route.fulfill({ status: 204 });
    });
    await page.route("**/verify", async (route) => {
      await line.promise;
      verified = true;
      return route.fulfill({ status: 302, headers: { Location: "/" } });
    });
    await page.route("**/api/access", async (route) => {
      await first.promise;
      return verified
        ? sendAccess(route, anonymousAccess)
        : route.fulfill({
            status: 403,
            json: { error: { code: "challenge_required" } },
          });
    });
    await page.route("**/api/session", (route) =>
      route.fulfill({ json: newSession }),
    );
    const turns: string[] = [];
    await page.route("**/api/turn", (route) => {
      turns.push(route.request().postDataJSON().query);
      return route.fulfill({ json: rejectedReply });
    });
    await typeWhileLeaving(page, typed);
    await page.goto("/");
    const box = page.getByRole("search").getByRole("textbox");
    await box.fill(before);
    if (sent) await box.press("Enter");
    const returned = page.waitForEvent("load");
    first.resolve();
    const saved = await line.promise;
    await returned;
    if (sent)
      await expect(page.locator(".assistant")).toContainText("測試搜尋回覆");
    await composerReady(page);
    await expect(box).toHaveValue(typed);
    expect(turns).toEqual(sent ? [before] : []);
    if (!sent) return;
    // The question keeps its ID and its time.
    const last = await page.evaluate(() => localStorage.getItem("test.saved"));
    expect(JSON.parse(last ?? "")).toEqual({
      ...JSON.parse(saved ?? ""),
      followUp: { text: typed },
    });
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

test("New search forgets a question queued for access", async ({ page }) => {
  const gate = Promise.withResolvers<void>();
  const posts: string[] = [];
  await page.route("**/api/access", async (route) => {
    await gate.promise;
    return sendAccess(route, anonymousAccess);
  });
  await page.route("**/api/session", (route) => {
    posts.push(route.request().method());
    return route.fulfill({ json: newSession });
  });
  try {
    await page.goto("/?lang=en");
    const box = advance(page);
    await box.fill("Private draft");
    await box.press("Enter");
    await newSearch(page, "en").click();
    await expect(box).toHaveValue("");
    gate.resolve();
    await composerReady(page);
    expect(posts).toEqual([]);
  } finally {
    gate.resolve();
  }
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
  await expect(page.locator(".results")).toBeVisible();
  await expect(box).toHaveValue("What about lake levels?");
  const name = "Start a new search and keep your question";
  await page.getByRole("button", { name }).click();
  await expect(box).toBeEnabled();
  await expect(box).toHaveValue("What about lake levels?");
  expect(turns).toHaveLength(1);
});

test("typing on return keeps the saved draft behind the switch", async ({
  page,
}) => {
  const gate = Promise.withResolvers<void>();
  await page.addInitScript((key) => {
    sessionStorage.setItem(key, JSON.stringify({ draft: "Rivers" }));
  }, savedKey);
  await page.route("**/api/access", async (route) => {
    await gate.promise;
    await sendAccess(route, anonymousAccess);
  });
  await page.goto("/?lang=en");
  const box = advance(page);
  await box.fill("Lakes");
  gate.resolve();
  await composerReady(page);
  const previous = page.locator(".switch-question");
  // Neither was sent, so each is a draft.
  for (const [typed, behind] of [
    ["Lakes", "Rivers"],
    ["Rivers", "Lakes"],
    ["Lakes", "Rivers"],
  ]) {
    await expect(box).toHaveValue(typed);
    await expect(previous).toHaveText(`Edit draft: ${behind}`);
    await previous.click();
  }
});
