import { expect, test } from "@playwright/test";
import type { Page } from "@playwright/test";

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
  results(page).getByRole("group", {
    name: "關聯較弱的結果",
    includeHidden: true,
  });

test("says plainly when nothing is relevant, before the collapsed results", async ({
  page,
}) => {
  await page.goto("/");
  await ask(page, "火星探測影像");
  await expect(lastAnswer(page)).toContainText(
    "沒有找到和這次描述明顯相關的資料，可以換個說法再試。5 筆關聯較弱的結果預設收合。",
  );
  const notice = results(page).getByRole("note", { name: "相關性說明" });
  await expect(notice.locator("strong")).toHaveText(
    "沒有找到和這次描述明顯相關的資料",
  );
  await expect(notice).toContainText(
    "可以換個說法或改用更常見的名稱再試。關聯較弱的結果預設收合在下方。",
  );
  // No condition ran, so the suggestion does not mention relaxing one.
  await expect(notice).not.toContainText("放寬");
  // All five results are returned and ranked, but none is in view.
  const cards = results(page).locator(".result-card");
  await expect(cards).toHaveCount(5);
  await expect(results(page).locator(".result-card:visible")).toHaveCount(0);
  const toggle = results(page).getByRole("button", {
    name: "顯示 5 筆關聯較弱的結果",
  });
  await expect(toggle).toHaveAttribute("aria-expanded", "false");
  await expect(weakRegion(page)).toBeHidden();
  // The honest notice comes before the button that reveals the results.
  const order = await results(page)
    .locator(".relevance-notice, .weak-toggle")
    .evaluateAll((items) => items.map((item) => item.className));
  expect(order).toEqual(["relevance-notice", "weak-toggle"]);

  await toggle.click();
  await expect(weakRegion(page)).toBeVisible();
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
  await expect(lastAnswer(page)).toContainText(
    "找到 2 筆相關資料。另有 3 筆關聯較弱的結果，預設收合。",
  );
  await expect(
    results(page).getByRole("note", { name: "相關性說明" }),
  ).toHaveCount(0);
  const visible = results(page).locator(".result-card:visible");
  await expect(visible).toHaveCount(2);
  await expect(visible.locator(".card-rank")).toHaveText(["01", "02"]);
  await expect(visible.locator(".weak-label")).toHaveCount(0);

  // A real button: reachable by keyboard and announcing its state.
  const toggle = results(page).getByRole("button", {
    name: "顯示 3 筆關聯較弱的結果",
  });
  await expect(toggle).toHaveAttribute("aria-expanded", "false");
  const region = await toggle.getAttribute("aria-controls");
  await expect(weakRegion(page)).toHaveAttribute("id", region!);
  await expect(weakRegion(page)).toBeHidden();
  await toggle.focus();
  await page.keyboard.press("Enter");

  const collapse = results(page).getByRole("button", {
    name: "收合 3 筆關聯較弱的結果",
  });
  await expect(collapse).toHaveAttribute("aria-expanded", "true");
  await expect(collapse).toBeFocused();
  await expect(visible).toHaveCount(5);
  // Each weaker card keeps its rank and says it is weaker.
  const weak = weakRegion(page).locator(".result-card");
  await expect(weak.locator(".card-rank")).toHaveText(["03", "04", "05"]);
  await expect(weak.locator(".weak-label")).toHaveText([
    "關聯較弱",
    "關聯較弱",
    "關聯較弱",
  ]);

  await page.keyboard.press("Space");
  await expect(
    results(page).getByRole("button", { name: "顯示 3 筆關聯較弱的結果" }),
  ).toHaveAttribute("aria-expanded", "false");
  await expect(visible).toHaveCount(2);
});

test("a printed page keeps the collapsed state and its count", async ({
  page,
}) => {
  await page.goto("/");
  await ask(page, "颱風路徑");
  await page.emulateMedia({ media: "print" });
  const toggle = results(page).getByRole("button", {
    name: "顯示 3 筆關聯較弱的結果",
  });
  await expect(toggle).toBeVisible();
  await expect(results(page).locator(".result-card:visible")).toHaveCount(2);
  await toggle.click();
  await expect(results(page).locator(".result-card:visible")).toHaveCount(5);
});
