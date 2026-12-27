import type { APIRequestContext, Page } from "@playwright/test";
import { expect, test } from "@playwright/test";

import { activeAlert } from "./access-fixture";
import { ask } from "./ask";
import { advance, search } from "./english-fixture";

async function submit(page: Page, query: string) {
  const composer = page.getByRole("textbox", { name: "搜尋或追問" });
  await composer.fill(query);
  await page.getByRole("button", { name: "送出搜尋" }).click();
}

/** Keep the slot until the competing turn has received its reply. */
async function withHeldSlot<T>(
  request: APIRequestContext,
  origin: string,
  compete: () => Promise<T>,
) {
  const headers = { Origin: origin };
  const session = await request.post("/api/session", { headers, data: {} });
  expect(session.status()).toBe(200);
  const { token } = await session.json();
  const holder = request.post("/api/turn", {
    headers: { ...headers, Authorization: `Bearer ${token}` },
    data: { query: "佔用名額", version: 0 },
    timeout: 20_000,
  });
  try {
    const started = await request.get("/__fixture/slot/started");
    expect(started.status()).toBe(204);
    return await compete();
  } finally {
    const [released, held] = await Promise.all([
      request.post("/__fixture/slot/release"),
      holder,
    ]);
    expect(released.status()).toBe(204);
    expect(held.status()).toBe(200);
  }
}

test("reloading a running search shows the lost reply and earlier searches", async ({
  page,
  request,
}) => {
  await page.goto("/?lang=en");
  await ask(page, "氣候");
  const lookup = page.waitForResponse(
    (response) =>
      response.url().endsWith("/api/session") &&
      !!response.request().headers()["x-search-turn"],
  );
  await search(page, "佔用名額");
  expect((await request.get("/__fixture/slot/started")).status()).toBe(204);
  try {
    await page.reload();
    expect((await (await lookup).json()).status).toBe("failed");
    await expect(activeAlert(page)).toContainText("started but didn’t finish");
    await expect(
      page.getByRole("button", { name: /Search again · 1 question/ }),
    ).toBeVisible();
    await expect(advance(page)).toHaveValue("");
  } finally {
    await request.post("/__fixture/slot/release");
  }
});

test("a full queue still shows the help numbers", async ({
  page,
  request,
  baseURL,
}) => {
  await page.goto("/");
  const result = await withHeldSlot(request, baseURL!, async () => {
    const response = page.waitForResponse("**/api/turn");
    await submit(page, "自殺率");
    return (await (await response).json()).result;
  });
  expect(result.status).toBe("degraded");
  expect(result.search.applied_conditions).toBeNull();
  expect(result.search.relevant_count).toBeNull();
  const latest = page.locator(".results").last();
  const notice = latest.locator(".turn-notice");
  await expect(notice).toHaveCount(1);
  await expect(notice).toBeVisible();
  await expect(notice).toHaveText(result.message.text);
  await expect(latest.locator(".applied-item")).toHaveCount(0);
  await expect(latest.getByRole("region", { name: "AI 摘要" })).toHaveCount(0);
  await expect(page.locator(".help-note")).toHaveCount(1);
});

test("a full queue refuses a distress message before retrieval", async ({
  page,
  request,
  baseURL,
}) => {
  await page.goto("/");
  await withHeldSlot(request, baseURL!, async () => {
    await submit(page, "求助測試");
    await expect(page.locator(".message .crisis-lines")).toHaveCount(1);
    await expect(page.locator(".results, .overview")).toHaveCount(0);
  });
});

test("a full queue retries a follow-up with its filters", async ({
  page,
  request,
  baseURL,
}) => {
  await page.goto("/");
  await submit(page, "颱風路徑，2024 年");
  const latest = page.locator(".results").last();
  const conditions = latest.locator(".applied-item");
  await expect(conditions).toHaveText(["資料涵蓋與 2024 年重疊"]);

  await withHeldSlot(request, baseURL!, async () => {
    const busy = page.waitForResponse("**/api/turn");
    await submit(page, "只要 CSV");
    const refusal = await busy;
    expect(refusal.status()).toBe(429);
    expect((await refusal.json()).error.code).toBe("busy");
    await expect(page.locator(".progress")).toContainText("搜尋服務忙碌");
    await expect(page.locator(".turn-announcement")).toContainText(
      "搜尋服務忙碌",
    );
    await expect(page.locator(".progress-hint")).toContainText("自動重試");
    await expect(conditions).toHaveText(["資料涵蓋與 2024 年重疊"]);
  });

  await expect(conditions).toHaveText([
    "資料涵蓋與 2024 年重疊",
    "至少列有 CSV",
  ]);
  await expect(latest.locator(".condition-changes")).toContainText(
    "保留：2024 年",
  );
  await expect(page.locator(".message.user")).toHaveCount(2);
  await expect(activeAlert(page)).toHaveCount(0);
});

test("after three busy retries the visitor can keep the search", async ({
  page,
}) => {
  await page.goto("/");
  await submit(page, "颱風路徑，2024 年，只要 CSV");
  const results = page.locator(".results");
  const filters = ["資料涵蓋與 2024 年重疊", "至少列有 CSV"];
  await expect(results.locator(".applied-item")).toHaveText(filters);

  const attempts: unknown[] = [];
  await page.route("**/api/turn", (route) => {
    attempts.push(route.request().postDataJSON());
    if (attempts.length > 4) return route.continue();
    return route.fulfill({
      status: 429,
      headers: { "Retry-After": "1" },
      json: { error: { code: "busy" } },
    });
  });
  await submit(page, "只要 2024 年");
  const alert = page.locator(".state-notice");
  await expect(alert).toContainText("這次沒有修改條件", { timeout: 15_000 });
  await expect(alert.locator(".retry-countdown")).toHaveText(
    "現在可以按「重試這次搜尋」。",
  );
  expect(attempts).toHaveLength(4);
  await expect(results).toHaveCount(1);
  await expect(results.locator(".applied-item")).toHaveText(filters);

  await alert.getByRole("button", { name: "重試這次搜尋" }).click();
  await expect(results).toHaveCount(2);
  await expect(results.last().locator(".applied-item")).toHaveText(filters);
  expect(attempts).toHaveLength(5);
  for (const body of attempts) {
    expect(body).toMatchObject({ query: "只要 2024 年", version: 1 });
  }
});

test("a follow-up that never got a place still shows the help numbers", async ({
  page,
}) => {
  await page.goto("/");
  await submit(page, "颱風路徑");
  await expect(page.locator(".results")).toHaveCount(1);
  await expect(page.locator(".help-note")).toHaveCount(0);
  await page.route("**/api/turn", (route) =>
    route.fulfill({
      status: 429,
      headers: { "Retry-After": "1" },
      json: { error: { code: "busy" } },
    }),
  );
  await submit(page, "自殺率");
  await expect(activeAlert(page)).toBeVisible({
    timeout: 15_000,
  });
  await expect(page.locator(".help-note")).toBeVisible();
  await expect(page.locator(".help-note")).toHaveCount(1);
});
