import { guestAccess, privateAccess, userAccess } from "./access-fixture";
import { expect, test } from "@playwright/test";
import type { Access } from "../src/api";
import type { Page, Route } from "@playwright/test";

// A busy reply means the service did not admit the search. The page waits
// for the advertised time and sends the same request again by itself; a
// public entrance returns the quota of a busy reply, so this holds in every
// access mode. The CI website runs in private mode; tests choose the mode the
// page sees.
function useAccess(page: Page, access: Access) {
  return page.route("**/api/access", (route) =>
    route.fulfill({ json: access }),
  );
}

async function submit(page: Page, query: string) {
  await page.getByRole("textbox", { name: "搜尋或追問" }).fill(query);
  await page.getByRole("button", { name: "送出搜尋" }).click();
}

function busy(route: Route, code = "busy", seconds = 1) {
  return route.fulfill({
    status: 429,
    headers: { "Retry-After": String(seconds) },
    contentType: "application/json",
    body: JSON.stringify({ error: { code } }),
  });
}

test("private mode: a busy search shows a waiting state and completes without resending", async ({
  page,
}) => {
  const bodies: unknown[] = [];
  let release = () => {};
  const hold = new Promise<void>((resolve) => {
    release = resolve;
  });
  await useAccess(page, privateAccess);
  await page.route("**/api/turn", async (route) => {
    bodies.push(route.request().postDataJSON());
    if (bodies.length === 1) return busy(route, "busy", 2);
    await hold;
    await route.continue();
  });
  await page.goto("/");
  await submit(page, "氣候");
  await expect(page.getByRole("status")).toContainText("正在等候搜尋名額");
  await expect(page.locator(".progress-hint")).toContainText(
    "約 2 秒後自動重試（第 1／3 次），不需要重新送出。",
  );
  await expect(
    page.getByRole("textbox", { name: "搜尋或追問" }),
  ).toBeDisabled();
  await page.screenshot({
    path: "test-results/busy-waiting.png",
    fullPage: true,
  });
  await expect(page.getByRole("status")).toContainText("正在處理你的搜尋");
  release();
  await expect(page.locator(".results")).toHaveCount(1);
  await expect(page.getByRole("alert")).toHaveCount(0);
  await expect(page.locator(".message.user")).toHaveCount(1);
  expect(bodies).toHaveLength(2);
  expect(bodies[1]).toEqual(bodies[0]);
});

for (const [name, access] of [
  ["guest", guestAccess],
  ["signed-in user", userAccess],
] as const) {
  test(`public ${name}: a busy search waits and retries by itself`, async ({
    page,
  }) => {
    const bodies: unknown[] = [];
    await useAccess(page, access);
    await page.route("**/api/turn", (route) => {
      bodies.push(route.request().postDataJSON());
      return bodies.length === 1 ? busy(route, "busy", 2) : route.continue();
    });
    await page.goto("/");
    await submit(page, "氣候");
    await expect(page.getByRole("status")).toContainText("正在等候搜尋名額");
    await expect(page.locator(".progress-hint")).toContainText(
      "約 2 秒後自動重試（第 1／3 次），不需要重新送出。",
    );
    await page.screenshot({
      path: `test-results/busy-public-${access.principal.kind}.png`,
      fullPage: true,
    });
    await expect(page.locator(".results")).toHaveCount(1);
    await expect(page.getByRole("alert")).toHaveCount(0);
    await expect(page.locator(".message.user")).toHaveCount(1);
    expect(bodies).toHaveLength(2);
    expect(bodies[1]).toEqual(bodies[0]);
  });

  test(`public ${name}: a search that stays busy stops retrying and leaves the choice to the user`, async ({
    page,
  }) => {
    const bodies: unknown[] = [];
    await useAccess(page, access);
    await page.route("**/api/turn", (route) => {
      bodies.push(route.request().postDataJSON());
      return bodies.length <= 4 ? busy(route) : route.continue();
    });
    await page.goto("/");
    await submit(page, "氣候");
    const alert = page.getByRole("alert");
    await expect(alert).toContainText("服務正在處理其他搜尋", {
      timeout: 15_000,
    });
    // The first attempt plus three automatic retries, then nothing more.
    expect(bodies).toHaveLength(4);
    await expect(alert).not.toContainText("額度");
    await expect(alert.locator(".retry-countdown")).toBeVisible();
    await expect(alert.locator(".retry-countdown")).toHaveText(
      "現在可以按「重試這次搜尋」。",
    );
    await page.waitForTimeout(500);
    expect(bodies).toHaveLength(4);
    await alert.getByRole("button", { name: "重試這次搜尋" }).click();
    await expect(page.locator(".results")).toHaveCount(1);
    await expect(page.getByRole("alert")).toHaveCount(0);
    await expect(page.locator(".message.user")).toHaveCount(1);
    expect(bodies).toHaveLength(5);
    for (const body of bodies) expect(body).toEqual(bodies[0]);
  });
}

for (const code of ["session_busy", "rate_limited", "quota_exceeded"])
  test(`${code} is not retried automatically`, async ({ page }) => {
    let calls = 0;
    await useAccess(page, privateAccess);
    await page.route("**/api/turn", (route) => {
      calls++;
      return busy(route, code);
    });
    await page.goto("/");
    await submit(page, "氣候");
    await expect(page.getByRole("alert")).toBeVisible();
    await page.waitForTimeout(1500);
    expect(calls).toBe(1);
  });
