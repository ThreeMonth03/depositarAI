import { expect, test } from "@playwright/test";
import type { Page } from "@playwright/test";

// The CI fixture holds the only search slot for six seconds while it answers
// "佔用名額", and a turn waits at most two seconds for the slot. A turn that
// cannot get the slot gets a plain search: the latest text alone, with no
// conditions, reranking or AI overview, and the conditions stay as they were.
const ORIGIN = { Origin: "http://127.0.0.1:8080" };

async function ask(page: Page, query: string) {
  await page.getByRole("textbox", { name: "搜尋或追問" }).fill(query);
  await page.getByRole("button", { name: "送出搜尋" }).click();
  await expect(page.getByRole("textbox", { name: "搜尋或追問" })).toBeEnabled({
    timeout: 15_000,
  });
}

function overview(page: Page) {
  return page.locator(".results").last().getByRole("region", {
    name: "AI 摘要",
  });
}

test("a busy service shows plain results and keeps the conditions", async ({
  page,
  request,
}) => {
  const overviews: string[] = [];
  page.on("request", (sent) => {
    if (new URL(sent.url()).pathname === "/api/overview")
      overviews.push(sent.url());
  });
  await page.goto("/");
  await ask(page, "颱風路徑");
  await expect(overview(page)).toContainText("颱風路徑");
  expect(overviews).toHaveLength(1);

  // Another visitor's search takes the only slot.
  const session = await request.post("/api/session", {
    headers: ORIGIN,
    data: {},
  });
  expect(session.status()).toBe(200);
  const { token } = await session.json();
  const holder = request.post("/api/turn", {
    headers: { ...ORIGIN, Authorization: `Bearer ${token}` },
    data: { query: "佔用名額", version: 0 },
    timeout: 20_000,
  });
  await page.waitForTimeout(1_000);

  await ask(page, "只要 CSV");
  const latest = page.locator(".results").last();
  const plain = latest.locator(".condition-notice");
  await expect(plain.locator(".condition-caption")).toHaveText("未套用：CSV");
  const about = plain.getByText("關於這次結果", { exact: true });
  await expect(about).toBeVisible();
  await about.click();
  await expect(plain).toContainText("下次搜尋沿用：颱風路徑");
  await expect(plain).toContainText("未套用的條件：CSV");
  await expect(plain).not.toContainText("沿用：颱風路徑 · CSV");
  await expect(latest.locator(".result-card")).not.toHaveCount(0);
  await expect(overview(page)).toHaveCount(0);
  await page.screenshot({
    path: "test-results/degraded-search.png",
    fullPage: true,
  });
  expect(overviews).toHaveLength(1);

  const held = await holder;
  expect(held.status()).toBe(200);
  expect((await held.json()).result.status).toBe("ok");

  // The plain search did not apply CSV: the next turn adds only the year.
  await ask(page, "2024");
  const applied = page
    .locator(".results")
    .last()
    .locator(".conditions")
    .locator(".applied-item");
  await expect(applied).toHaveCount(1);
  await expect(applied).toHaveText("資料涵蓋與 2024 年重疊");
});
