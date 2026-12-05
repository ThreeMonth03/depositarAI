import { expect, test } from "@playwright/test";

// The CI fixture reranker scores "火星探測影像" below the relevance floor for
// every result, and "颱風路徑" above it for the first two results only.
async function ask(page: import("@playwright/test").Page, query: string) {
  await page.getByRole("textbox", { name: "搜尋或追問" }).fill(query);
  await page.getByRole("button", { name: "送出搜尋" }).click();
  await expect(page.getByRole("textbox", { name: "搜尋或追問" })).toBeEnabled();
}

function lastAnswer(page: import("@playwright/test").Page) {
  return page.locator(".message.assistant").last();
}

test("says plainly when nothing reaches the relevance floor", async ({
  page,
}) => {
  await page.goto("/");
  await ask(page, "火星探測影像");
  await expect(lastAnswer(page)).toContainText(
    "沒有找到和這次描述明顯相關的資料。",
  );
  const results = page.locator(".results").last();
  await expect(results.locator(".result-card")).toHaveCount(5);
  const divider = results.getByRole("note").filter({ hasText: "關聯較弱" });
  await expect(divider).toHaveText("沒有明顯相關的結果，以下結果關聯較弱。");
  // The divider precedes the first card.
  await expect(
    results
      .locator(".result-card")
      .first()
      .locator("xpath=preceding-sibling::*[1]"),
  ).toHaveClass(/weak-divider/);
});

test("marks weaker results after the relevant ones", async ({ page }) => {
  await page.goto("/");
  await ask(page, "颱風路徑");
  await expect(lastAnswer(page)).toContainText(
    "找到 2 筆相關資料。另有 3 筆關聯較弱的結果。",
  );
  const results = page.locator(".results").last();
  const cards = results.locator(".result-card");
  await expect(cards).toHaveCount(5);
  await expect(results.locator(".weak-divider")).toHaveCount(1);
  await expect(
    cards.nth(2).locator("xpath=preceding-sibling::*[1]"),
  ).toHaveClass(/weak-divider/);
  await expect(results.locator(".weak-divider")).toHaveText(
    "以下結果與你的描述關聯較弱。",
  );
});
