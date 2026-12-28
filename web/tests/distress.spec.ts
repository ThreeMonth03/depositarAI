import type { Locator, Page } from "@playwright/test";
import { expect, test } from "@playwright/test";

import { helpPlace, helpText, namesSubject } from "../src/crisis-lines";
import startSite from "../src/generated/site";
import { getLocale, getMessages, setLocale, setSite } from "../src/locale";
import type { SearchMessage } from "../src/search/messages";
import { renderNotice } from "../src/search/notices";
import { searchNeedsHelp } from "../src/search/turn-views";
import { activeAlert } from "./access-fixture";
import { ask, askForError } from "./ask";
import { results as sampleResults } from "./english-fixture";

const languages = {
  "zh-TW": {
    opening: "你不必一個人撐著",
    elsewhere: "請撥打當地的緊急電話",
  },
  en: {
    opening: "You don’t have to face this alone.",
    elsewhere: "please call your local emergency number",
  },
} as const;
const NUMBERS = ["1925", "1995", "1980", "119"];

const lastReply = (page: Page) => page.locator(".message.assistant").last();
const numbers = (area: Page | Locator) => area.locator('a[href^="tel:"]');

for (const [language, copy] of Object.entries(languages)) {
  for (const width of [390, 1440]) {
    test(`shows where to get help in ${language} at ${width} px`, async ({
      page,
    }) => {
      await page.setViewportSize({ width, height: width === 390 ? 844 : 900 });
      await page.goto(`/?lang=${language}`);
      await ask(page, "求助測試", 15_000);

      const reply = page.locator(".message.assistant").last();
      await expect(reply).toContainText(copy.opening);
      await expect(reply).toContainText(copy.elsewhere);
      const links = reply.locator('a[href^="tel:"]');
      await expect(links).toHaveText(NUMBERS);
      for (const [index, number] of NUMBERS.entries())
        await expect(links.nth(index)).toHaveAttribute("href", `tel:${number}`);
      await expect(page.locator(".results")).toHaveCount(0);
      await expect(page.locator(".answer-feedback")).toHaveCount(0);

      // A screen reader hears the whole text and not only "a new reply".
      const spoken = page.locator('[aria-live="polite"].turn-announcement');
      for (const text of [copy.opening, ...NUMBERS, copy.elsewhere])
        await expect(spoken).toContainText(text);

      await expect(links.last()).toBeInViewport();
      await expect(page.getByRole("textbox")).toBeInViewport();
      expect(
        await page.evaluate(
          () =>
            document.documentElement.scrollWidth <=
            document.documentElement.clientWidth,
        ),
      ).toBe(true);
      await page.screenshot({
        path: `test-results/ui-preview/distress-${language}-${width}.png`,
        animations: "disabled",
      });
    });
  }
}

test("a stopped distress reply still gives help and the original choice", async ({
  page,
}) => {
  await page.goto("/?lang=zh-TW");
  const ready = Promise.withResolvers<void>();
  const release = Promise.withResolvers<void>();
  await page.route(
    "**/api/turn",
    async (route) => {
      const response = await route.fetch();
      expect(response.status()).toBe(200);
      ready.resolve();
      await release.promise;
      await route.abort().catch(() => {});
    },
    { times: 1 },
  );
  await page.getByRole("textbox").fill("求助測試");
  await page.getByRole("button", { name: "送出搜尋" }).click();
  await ready.promise;
  await page.getByRole("button", { name: "停止等待" }).click();
  release.resolve();
  await page.getByRole("button", { name: "查看搜尋結果" }).click();
  await expect(numbers(lastReply(page))).toHaveText(NUMBERS);
  await expect(
    page.getByRole("button", { name: "我是要找資料集" }),
  ).toBeEnabled();
  await expect(page.locator(".answer-feedback")).toHaveCount(0);
});

test("the click carries help even when the words name nothing", () => {
  const click: SearchMessage = {
    id: "1",
    role: "user",
    text: "求助測試",
    afterDistress: true,
  };
  const reply: SearchMessage = { id: "2", role: "assistant", text: "" };
  expect(helpPlace([click, reply])?.reply).toBe(reply);
});

test("restoring and editing inherit help from the chosen search", () => {
  const first: SearchMessage = {
    id: "1",
    role: "assistant",
    text: "",
    result: sampleResults(),
    searchVersion: 1,
    afterDistress: true,
    question: "rain",
  };
  const second: SearchMessage = {
    id: "2",
    role: "assistant",
    text: "",
    result: sampleResults(),
    searchVersion: 2,
    question: "birds",
  };
  const messages = [first, second];
  const restore = (version: number) =>
    searchNeedsHelp(messages, {
      text: "Back",
      edit: { op: "restore", version },
    });
  expect(restore(1)).toBe(true);
  expect(restore(2)).toBe(false);
  const restored = { ...first, id: "3", afterDistress: restore(1) };
  expect(helpPlace([...messages, restored])?.reply).toBe(restored);
  expect(
    searchNeedsHelp([...messages, restored], {
      text: "More",
      edit: { op: "repeat" },
    }),
  ).toBe(true);
  expect(helpPlace([...messages, restored, second])).toBeNull();
  const saved: SearchMessage = {
    id: "4",
    role: "assistant",
    text: "",
    searchVersion: 4,
    savedSearch: {
      version: 4,
      state: { ...sampleResults().state, topic: "suicide" },
    },
  };
  expect(
    searchNeedsHelp([saved], {
      text: "Back",
      edit: { op: "restore", version: 4 },
    }),
  ).toBe(true);
});

test("help stays through edits until the next question", async ({ page }) => {
  await page.goto("/?lang=zh-TW");
  await ask(page, "求助測試，氣候觀測樣本", 15_000);
  const search = page.getByRole("button", { name: "我是要找資料集" });
  await expect(search).toBeVisible();
  const copy = page.getByRole("button", { name: /複製連結|複製目前搜尋/ });
  await expect(copy).toHaveCount(0);
  async function checkHelp() {
    const reply = lastReply(page);
    await expect(reply.locator(".help-note + .results")).toHaveCount(1);
    await expect(numbers(reply)).toHaveText(NUMBERS);
    await expect(page.locator(".help-note")).toHaveCount(1);
    await expect(copy).toHaveCount(0);
  }
  await search.click();
  await checkHelp();
  const filters = page.getByRole("group", { name: "調整搜尋條件" });
  await filters.getByRole("button", { name: "時間", exact: true }).click();
  await filters.getByLabel("起始年份").selectOption("2023");
  await filters
    .getByRole("button", { name: "套用並搜尋", exact: true })
    .click();
  await expect(page.locator(".message.assistant")).toHaveCount(3);
  await checkHelp();
  await page.getByRole("button", { name: "載入更多結果" }).click();
  await expect(page.locator(".message.assistant")).toHaveCount(4);
  await checkHelp();
  await ask(page, "颱風路徑", 15_000);
  await expect(page.locator(".help-note")).toHaveCount(0);
  await page.locator(".restore-search").last().click();
  await expect(page.locator(".message.assistant")).toHaveCount(6);
  await checkHelp();
});

test("no link is offered for a question that brings the help lines", async ({
  page,
}) => {
  await page.goto("/?lang=en");
  const copy = page.getByRole("button", {
    name: /Copy link|Copy current search/,
  });
  await ask(page, "suicide rates by county", 15_000);
  await expect(lastReply(page).locator(".help-note + .results")).toHaveCount(1);
  await expect(copy).toHaveCount(0);
  // The line moves on with the next question, but the first one stays as it is.
  await ask(page, "typhoon tracks", 15_000);
  await expect(page.locator(".message.assistant")).toHaveCount(2);
  await expect(page.locator(".help-note")).toHaveCount(0);
  await expect(copy).toHaveText("Copy current search");
});

test("a search works before and after the reply", async ({ page }) => {
  await page.goto("/?lang=zh-TW");
  await ask(page, "颱風路徑", 15_000);
  await ask(page, "求助測試", 15_000);
  const reply = page.locator(".message.assistant").last();
  await expect(reply.locator('a[href^="tel:"]')).toHaveText(NUMBERS);
  await expect(reply.locator(".turn-notice")).toHaveCount(0);
  await ask(page, "颱風路徑", 15_000);
  await expect(page.locator(".message.assistant").last()).toContainText(
    "颱風路徑",
  );
});

for (const [language, query] of [
  ["zh-TW", "各縣市自殺死亡率"],
  ["en", "suicide rates by county"],
] as const)
  for (const width of [390, 1440])
    test(`shows one line of help above results in ${language} at ${width} px`, async ({
      page,
    }) => {
      await page.setViewportSize({ width, height: width === 390 ? 844 : 900 });
      await page.goto(`/?lang=${language}`);
      await ask(page, query, 15_000);
      const reply = lastReply(page);
      await expect(numbers(reply)).toHaveText(NUMBERS);
      await expect(reply.locator(".help-note")).toContainText(
        language === "en" ? "in Taiwan" : "在臺灣",
      );
      const line = await reply.locator(".help-note").boundingBox();
      const results = await reply.locator(".results").boundingBox();
      expect(line!.y + line!.height).toBeLessThanOrEqual(results!.y);
      await page.screenshot({
        path: `test-results/ui-preview/help-note-${language}-${width}.png`,
        animations: "disabled",
      });
    });

test("one line follows the last typed message", async ({ page }) => {
  await page.goto("/?lang=zh-TW");
  const line = page.locator(".help-note");
  await ask(page, "颱風路徑", 15_000);
  await expect(line).toHaveCount(0);
  await ask(page, "用 Python 畫自殺率", 15_000);
  await expect(lastReply(page).locator(".results")).toHaveCount(0);
  await expect(numbers(lastReply(page))).toHaveText(NUMBERS);
  // A second match moves the line, and a filter goes on with the same search.
  await ask(page, "自傷通報", 15_000);
  await expect(line).toHaveCount(1);
  await expect(lastReply(page).locator(".help-note + .results")).toHaveCount(1);
  const filters = page.getByRole("group", { name: "調整搜尋條件" });
  await filters.getByRole("button", { name: "時間", exact: true }).click();
  await filters.getByLabel("起始年份").selectOption("2023");
  await filters
    .getByRole("button", { name: "套用並搜尋", exact: true })
    .click();
  await expect(page.locator(".message.assistant")).toHaveCount(4);
  await expect(line).toHaveCount(1);
  await expect(lastReply(page).locator(".help-note + .results")).toHaveCount(1);
  await ask(page, "颱風路徑", 15_000);
  await expect(lastReply(page).locator(".results")).toHaveCount(1);
  await expect(line).toHaveCount(0);
});

test("the line moves with more results, and is read out once before them", async ({
  page,
}) => {
  await page.goto("/?lang=zh-TW");
  const spoken = page.locator(".turn-announcement");
  await ask(page, "氣候觀測樣本，自殺", 15_000);
  await expect(spoken).toHaveText(/^如果你或身邊的人需要聊聊，.*119。.*筆/);
  await page.getByRole("button", { name: "載入更多結果" }).click();
  await expect(page.getByText("已載入更多結果", { exact: true })).toBeVisible();
  await expect(page.locator(".help-note")).toHaveCount(1);
  await expect(lastReply(page).locator(".help-note + .results")).toHaveCount(1);
  await expect(spoken).toHaveText(/筆/);
  await expect(spoken).not.toContainText("1925");
});

test("the line comes before the one about changed conditions", async ({
  page,
}) => {
  await page.goto("/?lang=zh-TW");
  const spoken = page.locator(".turn-announcement");
  const both = lastReply(page).locator(".help-note, .condition-changes");
  await ask(page, "找氣候觀測樣本，只要 PDF", 15_000);
  await ask(page, "改成 CSV，自殺", 15_000);
  await expect(both).toHaveText([/1925/, /^新增：CSV。移除：PDF。/]);
  await expect(spoken).toHaveText(/119。 [^。]+。 新增：CSV。/);
  await page.getByRole("button", { name: "載入更多結果" }).click();
  await expect(page.locator(".message.assistant")).toHaveCount(3);
  await expect(both).toHaveText([/1925/, /^新增：CSV。移除：PDF。/]);
  await expect(spoken).not.toHaveText(/1925|CSV/);
  // The help for a person in distress comes without that line.
  await ask(page, "求助測試", 15_000);
  await expect(both).toHaveCount(0);
  await expect(spoken).toHaveText(/^聽起來你現在很難受。/);
  await expect(spoken).not.toContainText("條件");
});

test("the full help text never comes with the line", async ({ page }) => {
  await page.goto("/?lang=zh-TW");
  await ask(page, "求助測試，自殺", 15_000);
  await expect(numbers(page)).toHaveText(NUMBERS);
  await expect(page.locator(".crisis-lines")).toHaveCount(1);
  await expect(page.locator(".help-note")).toHaveCount(0);
});

test("shows the line above an error", async ({ page }) => {
  await page.goto("/?lang=zh-TW");
  await page.route("**/api/turn", (route) =>
    route.fulfill({
      status: 503,
      json: { error: { code: "upstream_unavailable" } },
    }),
  );
  await askForError(page, "自殺防治");
  await expect(activeAlert(page)).toBeVisible();
  await expect(numbers(page)).toHaveText(NUMBERS);
  await expect(page.locator(".turn-announcement")).toContainText("1925");
});

test("only plain names of the subject bring the line", () => {
  for (const text of [
    "青少年自残统计",
    "自\n残统计",
    "自 殺 率",
    "青少年輕生",
    "歷年輕生人數",
    "老年輕生",
    "如何結束自己的生命",
    "傷害自己的學生",
    "ＳＵＩＣＩＤＥ",
    "SELF  HARM",
    "Self-harm admissions",
    "people who killed\nthemselves",
    "ending one's own life",
  ])
    expect(namesSubject(text), text).toBe(true);
  for (const text of [
    "來自傷患的問卷",
    "資料來自 傷患",
    "年輕生育率",
    "輕生活市集",
    "安樂死法案",
    "I am dying to see old maps",
    "the end of life on Mars",
  ])
    expect(namesSubject(text), text).toBe(false);
});

test("another site shows no words about numbers it doesn't have", async () => {
  const notice = { code: "distress", params: {} } as const;
  const previous = getLocale();
  setSite({ ...startSite, address: "https://example.org" });
  try {
    for (const locale of ["zh-TW", "en"] as const) {
      await setLocale(locale);
      const m = getMessages();
      expect(renderNotice(notice, m.notices)).toBe(m.support);
      expect(helpText(m)).toBe([m.support, m.emergency].join("\n"));
    }
  } finally {
    setSite(startSite);
    await setLocale(previous);
  }
});
