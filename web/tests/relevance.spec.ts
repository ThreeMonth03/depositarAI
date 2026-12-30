import type { Page } from "@playwright/test";
import { expect, test } from "@playwright/test";

import site from "../src/generated/site";
import { ask, openDetails } from "./ask";
import {
  fixture,
  reply as replyWithCards,
  results as sample,
  sampleCards,
  search,
} from "./english-fixture";

// The CI fixture reranker scores "火星探測影像" below the relevance floor for
// every result, and "颱風路徑" above it for the first two results only.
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

test("says that nothing fits closely and shows all that comes close", async ({
  page,
}) => {
  await page.goto("/");
  await ask(page, "火星探測影像");
  await expect(results(page).locator(".result-total")).toContainText(
    "沒有完全符合的，這 5 筆比較接近",
  );
  await expect(page.locator(".turn-announcement")).toHaveText(
    "搜尋已完成。沒有完全符合的，這 5 筆比較接近",
  );
  await expect(results(page).locator(".result-card")).toHaveCount(5);
  await expect(results(page).locator(".result-card:visible")).toHaveCount(5);
  await expect(results(page).locator(".more-results-toggle")).toHaveCount(0);
  const rephrase = results(page).getByRole("group", { name: "換個說法再找" });
  await expect(rephrase.getByRole("button")).toHaveText(["換個說法再找"]);
  const feedback = results(page).getByRole("group", {
    name: "這樣有幫助嗎？",
  });
  await expect(feedback).toBeVisible();
  await expect(results(page).locator(".answer-feedback")).toHaveCount(1);
  await lastAnswer(page).screenshot({
    path: "test-results/ui-preview/weaker-matches.png",
  });
});

test("a completed list names one confirmed or good match", async ({ page }) => {
  await fixture(page, (route) =>
    replyWithCards(
      route,
      sample({
        cards: sampleCards(1),
        relevant_count: route.request().postDataJSON().version ? 1 : null,
        more_relevant: false,
      }),
    ),
  );
  await page.goto("/?lang=en");
  await ask(page, "CSV datasets");
  await expect(results(page).locator(".result-total")).toHaveText(
    "1 dataset matches",
  );
  await ask(page, "Find rivers");
  await expect(results(page).locator(".result-total")).toHaveText(
    "1 good match",
  );
});

for (const [locale, intro, one, two] of [
  [
    "en",
    "Search complete. ",
    "No exact match. This one comes close:",
    "No exact match. These 2 come close:",
  ],
  [
    "zh-TW",
    "搜尋已完成。",
    "沒有完全符合的，這 1 筆比較接近",
    "沒有完全符合的，這 2 筆比較接近",
  ],
] as const) {
  test(`a single uncertain card and two weak ones stay in view (${locale})`, async ({
    page,
  }) => {
    await fixture(page, (route) => {
      if (route.request().postDataJSON().version)
        return replyWithCards(
          route,
          sample({
            cards: sampleCards(2),
            relevant_count: 0,
            applied_conditions: null,
          }),
        );
      const cards = sampleCards(1);
      cards[0].condition_status = "unknown";
      cards[0].condition_parts.time = "unknown";
      return replyWithCards(route, sample({ cards, relevant_count: null }));
    });
    await page.goto(`/?lang=${locale}`);
    for (const [question, heading, size] of [
      ["Find rivers in 2020", one, 1],
      ["Find lakes", two, 2],
    ] as const) {
      await ask(page, question);
      await expect(results(page).locator(".result-total")).toHaveText(heading);
      await expect(page.locator(".turn-announcement")).toHaveText(
        intro + heading,
      );
      await expect(results(page).locator(".result-card:visible")).toHaveCount(
        size,
      );
      await expect(results(page).locator(".more-results-toggle")).toHaveCount(
        0,
      );
    }
  });
}

test("collapses weaker results after the relevant ones and labels them when shown", async ({
  page,
}) => {
  await page.goto("/");
  await ask(page, "颱風路徑");
  await expect(lastAnswer(page).locator(".message-text")).toHaveCount(0);
  await expect(results(page).locator(".result-total")).toHaveText(
    "2 筆相關資料",
  );
  const visible = results(page).locator(".result-card:visible");
  await expect(visible).toHaveCount(2);
  await expect(visible.locator(".card-rank")).toHaveText(["1.", "2."]);
  await expect(weakRegion(page).getByRole("article")).toHaveCount(0);

  // A real button: reachable by keyboard and announcing its state.
  const toggle = results(page).getByRole("button", {
    name: "看更多",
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
  // Each weaker card keeps its rank below the heading that says so.
  const weak = weakRegion(page).locator(".result-card");
  await expect(weak.locator(".card-rank")).toHaveText(["3.", "4.", "5."]);
  await expect(
    weakRegion(page).getByRole("heading", { level: 3 }).first(),
  ).toHaveText("可能相關");

  await page.keyboard.press("Space");
  await expect(toggle).toHaveAttribute("aria-expanded", "false");
  await expect(visible).toHaveCount(2);
});

test("equal counts are announced once for each search", async ({ page }) => {
  await fixture(page, (route) => replyWithCards(route));
  await page.goto("/?lang=en");
  const live = page.locator(".turn-announcement");
  const messages = await live.evaluateHandle((region) => {
    const heard: string[] = [];
    new MutationObserver(() => {
      if (region.textContent?.startsWith("Search complete. "))
        heard.push(region.textContent);
    }).observe(region, {
      subtree: true,
      childList: true,
      characterData: true,
    });
    return heard;
  });
  const count = "2 good matches";
  for (const query of ["Rivers", "Lakes"]) {
    await search(page, query);
    await expect(lastAnswer(page).locator(".result-total")).toHaveText(count);
    await expect(live).toHaveText(`Search complete. ${count}.`);
  }
  expect(await messages.jsonValue()).toEqual([
    `Search complete. ${count}.`,
    `Search complete. ${count}.`,
  ]);
});

test("an empty search announces its own explanation", async ({ page }) => {
  const empty = sample({
    cards: [],
    relevant_count: 0,
    applied_conditions: null,
  });
  await fixture(page, (route) => replyWithCards(route, empty));
  await page.goto("/?lang=en");
  await search(page);
  await expect(page.locator(".turn-announcement")).toHaveText(
    "Search complete. No results found. Try a different search.",
  );
  await expect(page.locator(".more-results-toggle")).toHaveCount(0);
});

test("a comparison shows a match below the band without calling it close", async ({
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
  await expect(visible.locator(".card-rank")).toHaveText(["1.", "2.", "3."]);
  await expect(results(page).locator(".result-total")).toContainText(
    "3 筆結果",
  );
  await expect(weakRegion(page)).toBeHidden();
});

test("leaves the displayed cards open after a file row request", async ({
  page,
}) => {
  await page.goto("/");
  await ask(page, "颱風路徑");
  const titles = results(page).locator(".result-card:visible h3");
  const before = await titles.allTextContents();
  expect(before).toHaveLength(2);
  await ask(page, "請列出這份 CSV 檔案第 20 列到第 35 列");
  await expect(lastAnswer(page)).toContainText("無法讀取檔案內容");
  await expect(page.locator(".results")).toHaveCount(1);
  await expect(titles).toHaveText(before);
});

test("print follows each linked title with its dataset address", async ({
  page,
}) => {
  const cards = sampleCards(2);
  const url = site.address + "/dataset/" + "observations".repeat(20);
  cards[0].url = url;
  await fixture(page, (route) => replyWithCards(route, sample({ cards })));
  await page.goto("/?lang=en");
  await search(page);
  const link = results(page).locator(".card-title a");
  await expect(link).toHaveAttribute("href", url);
  const citation = results(page).locator(".overview-cite");
  await expect(citation).toBeVisible();
  await openDetails(results(page).locator(".result-card").first());
  const controls = page.locator(
    ".composer-area, .result-export, .answer-feedback, .card-toggle, " +
      ".card-actions",
  );
  await expect(controls.first()).toBeVisible();
  const address = () =>
    link.evaluate((node) => {
      const style = getComputedStyle(node, "::after");
      return { content: style.content, display: style.display };
    });
  expect((await address()).content).toBe("none");
  await page.emulateMedia({ media: "print" });
  await expect(link).toBeVisible();
  expect(await address()).toEqual({
    content: JSON.stringify(url),
    display: "block",
  });
  await expect(link).toHaveCSS("overflow-wrap", "anywhere");
  expect(
    await citation.evaluate(
      (node) => getComputedStyle(node, "::after").content,
    ),
  ).toBe('""');
  await expect(
    page.locator("button:visible:not(.condition-control > button)"),
  ).toHaveCount(0);
  await expect(controls.and(page.locator(":visible"))).toHaveCount(0);
  // The facts of an open card are printed.
  await expect(results(page).locator("dl").first()).toBeVisible();
  await expect(results(page).locator(".card-title").last()).toHaveText(
    cards[1].title,
  );
});

for (const [lang, years] of [
  ["en", "2020–2025"],
  ["zh-TW", "2020～2025 年"],
]) {
  test(`print keeps the applied filters in ${lang}`, async ({ page }) => {
    await fixture(page, (route) => replyWithCards(route));
    await page.goto(`/?lang=${lang}`);
    await ask(page, "River water quality");
    const filters = results(page).locator(".condition-control");
    await expect(filters.locator("button:first-child")).toHaveCount(2);
    await page.emulateMedia({ media: "print" });
    await expect(filters.locator("button:visible")).toHaveText([years, "CSV"], {
      useInnerText: true,
    });
    await expect(filters.locator(".condition-remove:visible")).toHaveCount(0);
  });
}

test("a printed page keeps the collapsed state and its count", async ({
  page,
}) => {
  await page.goto("/");
  await ask(page, "颱風路徑");
  await page.emulateMedia({ media: "print" });
  const toggle = results(page).locator(".more-results-toggle");
  await expect(toggle).toContainText("看更多");
  await expect(toggle).toHaveCSS("display", "contents");
  await expect(toggle).toBeVisible();
  await expect(toggle.locator("span")).toBeHidden();
  await expect(results(page).locator(".result-card:visible")).toHaveCount(2);
  await page.emulateMedia({ media: "screen" });
  await toggle.click();
  await page.emulateMedia({ media: "print" });
  await expect(toggle).toBeHidden();
  await expect(results(page).locator(".result-card:visible")).toHaveCount(5);
});

test("explains the file-content limit and keeps the earlier results", async ({
  page,
}) => {
  await page.goto("/");
  await ask(page, "颱風路徑");
  await ask(page, "裡面有寫到怎麼用 pandas 嗎？");
  await expect(lastAnswer(page).locator(".message-text")).toHaveText(
    /^我無法讀取檔案內容或計算檔案中的數值。可開啟資料集查看原始檔案。（參考編號 [0-9a-f]{12}）$/,
  );
  await expect(page.locator(".results")).toHaveCount(1);
  await expect(results(page).locator(".result-card:visible")).toHaveCount(2);
});
