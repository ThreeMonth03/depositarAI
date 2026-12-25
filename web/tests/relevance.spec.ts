import type { Page } from "@playwright/test";
import { expect, test } from "@playwright/test";

// The CI fixture reranker scores "火星探測影像" below the relevance floor for
// every result, and "颱風路徑" above it for the first two results only.
async function ask(page: Page, query: string) {
  await page.getByRole("textbox", { name: "搜尋或追問" }).fill(query);
  await page.getByRole("button", { name: "送出搜尋" }).click();
  await expect(page.getByRole("textbox", { name: "搜尋或追問" })).toBeEnabled();
}

function lastAnswer(page: Page) {
  return page.locator(".message.assistant").last();
}

const results = (page: Page) => page.locator(".results").last();
// Role queries skip hidden elements unless asked to include them.
const weakRegion = (page: Page) =>
  results(page).getByRole("region", {
    name: "可能相關",
    includeHidden: true,
  });

test("shows a zero relevance count and folds all weaker candidates", async ({
  page,
}) => {
  await page.goto("/");
  await ask(page, "火星探測影像");
  await expect(results(page).locator(".result-total")).toContainText(
    "0 筆高度相關",
  );
  await expect(results(page).locator(".result-card")).toHaveCount(5);
  const visible = results(page).locator(".result-card:visible");
  await expect(visible).toHaveCount(0);
  const toggle = results(page).getByRole("button", {
    name: "查看其他 5 筆可能相關的結果",
  });
  await expect(toggle).toHaveAttribute("aria-expanded", "false");
  await expect(weakRegion(page)).toBeHidden();
  const rephrase = results(page).getByRole("group", { name: "調整搜尋文字" });
  await expect(rephrase).toContainText("換個說法再試：");
  await expect(rephrase.getByRole("button")).toHaveText(["調整搜尋文字"]);
  const feedback = results(page).getByRole("group", {
    name: "這次結果有幫助嗎？",
  });
  await expect(feedback).toBeVisible();
  await expect(results(page).locator(".answer-feedback")).toHaveCount(1);
  await lastAnswer(page).screenshot({
    path: "test-results/ui-preview/weaker-matches.png",
  });

  await toggle.click();
  await expect(weakRegion(page)).toBeVisible();
  await expect(feedback).toBeVisible();
  await expect(results(page).locator(".result-card:visible")).toHaveCount(5);
  await expect(
    results(page).locator(".result-card .weak-label:visible"),
  ).toHaveCount(5);
});

test("collapses weaker results after the relevant ones and labels them when shown", async ({
  page,
}) => {
  await page.goto("/");
  await ask(page, "颱風路徑");
  await expect(lastAnswer(page).locator(".message-text")).toHaveCount(0);
  await expect(results(page).locator(".result-total")).toContainText(
    "2 筆高度相關",
  );
  const visible = results(page).locator(".result-card:visible");
  await expect(visible).toHaveCount(2);
  await expect(visible.locator(".card-rank")).toHaveText(["01", "02"]);
  await expect(visible.locator(".weak-label")).toHaveCount(0);

  // A real button: reachable by keyboard and announcing its state.
  const toggle = results(page).getByRole("button", {
    name: "查看其他 3 筆可能相關的結果",
  });
  await expect(toggle).toHaveAttribute("aria-expanded", "false");
  const region = await toggle.getAttribute("aria-controls");
  const disclosure = results(page).locator(`[id="${region}"]`);
  await expect(disclosure).toBeHidden();
  await expect(weakRegion(page)).toBeHidden();
  await toggle.focus();
  await page.keyboard.press("Enter");

  await expect(toggle).toHaveAttribute("aria-expanded", "true");
  await expect(toggle).toBeFocused();
  await expect(disclosure).toBeVisible();
  await expect(visible).toHaveCount(5);
  // Each weaker card keeps its rank and says it is weaker.
  const weak = weakRegion(page).locator(".result-card");
  await expect(weak.locator(".card-rank")).toHaveText(["03", "04", "05"]);
  await expect(weak.locator(".weak-label")).toHaveText([
    "可能相關",
    "可能相關",
    "可能相關",
  ]);

  await page.keyboard.press("Space");
  await expect(toggle).toHaveAttribute("aria-expanded", "false");
  await expect(visible).toHaveCount(2);
});

test("shows a comparison match below the band with its weaker label", async ({
  page,
}) => {
  await page.route("**/api/turn", async (route) => {
    const response = await route.fetch();
    const reply = await response.json();
    reply.result.followup_notice = { text: "我無法直接回答或比較數值。" };
    reply.result.comparison_visible_count = 3;
    await route.fulfill({ response, json: reply });
  });
  await page.goto("/");
  await ask(page, "颱風路徑");
  await expect(lastAnswer(page).locator(".turn-notice")).toHaveText(
    "我無法直接回答或比較數值。",
  );
  const visible = results(page).locator(".result-card:visible");
  await expect(visible.locator(".card-rank")).toHaveText(["01", "02", "03"]);
  await expect(results(page).locator(".result-total")).toContainText(
    "3 筆搜尋結果",
  );
  await expect(visible.locator(".weak-label")).toHaveText(["可能相關"]);
  await expect(weakRegion(page)).toBeHidden();
});

test("leaves the displayed cards open after a file row request", async ({
  page,
}) => {
  await page.goto("/");
  await ask(page, "颱風路徑");
  const cards = results(page).locator(".result-card:visible");
  const before = await cards.allTextContents();
  expect(before).toHaveLength(2);
  await ask(page, "請列出這份 CSV 檔案第 20 列到第 35 列");
  await expect(lastAnswer(page)).toContainText("無法讀取檔案內容");
  await expect(page.locator(".results")).toHaveCount(1);
  await expect(cards).toHaveText(before);
});

test("a printed page keeps the collapsed state and its count", async ({
  page,
}) => {
  await page.goto("/");
  await ask(page, "颱風路徑");
  await page.emulateMedia({ media: "print" });
  const toggle = results(page).getByRole("button", {
    name: "查看其他 3 筆可能相關的結果",
  });
  await expect(toggle).toBeVisible();
  await expect(results(page).locator(".result-card:visible")).toHaveCount(2);
  await toggle.click();
  await expect(results(page).locator(".result-card:visible")).toHaveCount(5);
});

test("explains the file-content limit and keeps the earlier results", async ({
  page,
}) => {
  await page.goto("/");
  await ask(page, "颱風路徑");
  await ask(page, "裡面有寫到怎麼用 pandas 嗎？");
  await expect(lastAnswer(page).locator(".message-text")).toHaveText(
    "我無法讀取檔案內容或計算檔案中的數值。可開啟資料集查看原始檔案。",
  );
  await expect(page.locator(".results")).toHaveCount(1);
  await expect(results(page).locator(".result-card:visible")).toHaveCount(2);
});
