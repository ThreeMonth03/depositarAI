import type { Locator, Page } from "@playwright/test";
import { expect, test } from "@playwright/test";

import { openDetails, searchEnded, switchCompared } from "./ask";
import {
  fixture,
  reply,
  results,
  sampleCards,
  search,
} from "./english-fixture";

// A small phone, and a window of 1280 × 1024 pixels at 400 percent.
const sizes = [
  { width: 320, height: 568 },
  { width: 320, height: 256 },
];

async function showCards(page: Page) {
  const cards = sampleCards(4);
  cards[0].title = "Water".repeat(20);
  await fixture(page, (route) =>
    reply(route, results({ cards, relevant_count: 4 })),
  );
  await page.goto("/?lang=en");
  await search(page);
  await searchEnded(page, 1);
  return page.locator(".result-card");
}

/** What lies over the top, the middle or the end of a control. */
const covers = (control: Locator) =>
  control.evaluate((element) => {
    const part = element.matches("[type=checkbox], [type=radio]")
      ? (element.closest("label") ?? element)
      : element;
    const { left, width, top, height } = part.getBoundingClientRect();
    return [0.1, 0.5, 0.9].flatMap((share) => {
      const found = document.elementFromPoint(
        left + width / 2,
        top + height * share,
      );
      if (found && (part.contains(found) || found.contains(part))) return [];
      return [found?.className ?? "outside the window"];
    });
  });

async function expectAllInReach(controls: Locator) {
  expect(await controls.count()).toBeGreaterThan(0);
  for (const control of await controls.all()) {
    await control.scrollIntoViewIfNeeded();
    expect(await covers(control), await control.innerText()).toEqual([]);
  }
}

async function expectNoSidewaysScroll(page: Page) {
  const extra = await page.evaluate(
    () =>
      document.documentElement.scrollWidth -
      document.documentElement.clientWidth,
  );
  expect(extra).toBe(0);
}

for (const size of sizes) {
  const name = `${String(size.width)} × ${String(size.height)}`;

  test(`every cell of a comparison is in reach at ${name}`, async ({
    page,
  }) => {
    await page.setViewportSize(size);
    const cards = await showCards(page);
    for (const index of [0, 1, 2]) {
      await openDetails(cards.nth(index));
      await switchCompared(cards.nth(index));
    }
    await cards
      .nth(2)
      .getByRole("button", { name: /^Compare these/ })
      .click();
    const dialog = page.getByRole("dialog");
    const table = dialog.getByRole("table");
    const cells = table.locator("tr > :not(:first-child)");
    expect(await cells.count()).toBeGreaterThan(12);
    const hidden = await cells.evaluateAll((all) =>
      all.flatMap((cell) => {
        cell.scrollIntoView({ block: "center", inline: "end" });
        const { left, width, top, height } = cell.getBoundingClientRect();
        const found = document.elementFromPoint(
          left + width / 2,
          top + height / 2,
        );
        return cell.contains(found) ? [] : [cell.textContent];
      }),
    );
    expect(hidden).toEqual([]);
    await expectAllInReach(dialog.getByRole("button"));
    await expectNoSidewaysScroll(page);
    // Only the table scrolls sideways, and not the dialog around it.
    expect(
      await dialog.evaluate((box) => box.scrollWidth - box.clientWidth),
    ).toBe(0);
  });

  test(`the download menu is in reach at ${name}`, async ({ page }) => {
    await page.setViewportSize(size);
    await showCards(page);
    await page.locator(".result-export > summary").click();
    await expectAllInReach(page.locator(".export-panel button"));
    await expectNoSidewaysScroll(page);
  });
}

for (const [width, height, font] of [
  [320, 568, 16],
  [320, 256, 16],
  [320, 900, 24],
  [600, 900, 24],
])
  test(`no button covers the field that the keyboard reaches at ${width} × ${height}, text of ${font} pixels`, async ({
    page,
  }) => {
    test.setTimeout(60_000);
    await page.setViewportSize({ width, height });
    // The size of text that a visitor chose in the browser.
    const browser = await page.context().newCDPSession(page);
    const fontSizes = { standard: font, fixed: font };
    await browser.send("Page.setFontSizes", { fontSizes });
    await showCards(page);
    await page.locator(".filter-disclosure").click();
    const tools = page.locator(".condition-tools");
    for (const filter of ["Edit filter: CSV", "Place", "Publisher"]) {
      const opener = tools.getByRole("button", { name: filter, exact: true });
      await opener.press("Enter");
      const form = tools.getByRole("form");
      await expect(form).toBeVisible();
      const cancel = form.getByRole("button", { name: "Cancel" });
      const isLast = () =>
        cancel.evaluate((button) => button === document.activeElement);
      const focused = form.locator(":focus");
      do {
        if ((await focused.count()) && !(await isLast()))
          expect(await covers(focused), filter).toEqual([]);
        await page.keyboard.press("Tab");
      } while (!(await isLast()));
      await expectNoSidewaysScroll(page);
      await page.keyboard.press("Escape");
      await expect(form).toHaveCount(0);
    }
  });

/** The words of an element, line by line. */
const linesOf = (element: Locator) =>
  element.evaluate(({ firstChild: text }) => {
    const lines = new Map<number, string>();
    const range = document.createRange();
    [...text!.textContent!].forEach((character, index) => {
      range.setStart(text!, index);
      range.setEnd(text!, index + 1);
      const { bottom } = range.getBoundingClientRect();
      lines.set(bottom, (lines.get(bottom) ?? "") + character);
    });
    return [...lines.values()].map((line) => line.trim());
  });

for (const { locale, query, text, total, isBeside } of [
  {
    locale: "zh-TW",
    query: "有幾筆水質的 CSV？",
    text: "有 12 筆資料集符合：標題或描述包含「水質」，時間 2020–2025，格式 CSV。另有 3 筆的資訊不足，無法確認是否符合。",
    total: "12 筆資料集",
    isBeside: true,
  },
  {
    locale: "en",
    query: "How many datasets are about water quality?",
    text: "58 datasets match: title or description contains “water”.",
    total: "58 datasets",
    isBeside: true,
  },
  {
    locale: "zh-TW",
    query: "河川水質",
    total: "沒有完全符合的資料集，以下 5 筆較為接近",
    isBeside: false,
  },
])
  test(`on a phone, the menu leaves the heading its line (${total})`, async ({
    page,
  }) => {
    const list = results({
      cards: sampleCards(5),
      relevant_count: text ? null : 0,
      applied_conditions: null,
    });
    await fixture(page, (route) =>
      reply(route, { ...list, ...(text && { followup_notice: { text } }) }),
    );
    await page.setViewportSize({ width: 390, height: 844 });
    await page.goto(`/?lang=${locale}`);
    await search(page, query);
    const heading = page.locator(".result-total");
    await expect(heading).toHaveText(total);
    const menu = page.locator(".result-export");
    const [title, button] = [
      (await heading.boundingBox())!,
      (await menu.boundingBox())!,
    ];
    if (isBeside) {
      // One line of text, and the button in the middle beside it.
      expect(title.height).toBeLessThan(button.height);
      expect(title.x + title.width).toBeLessThan(button.x);
      const sentence = page.locator(".count-rule");
      const rule = (await sentence.boundingBox())!;
      expect(rule.y).toBeGreaterThanOrEqual(button.y + button.height);
      expect(rule.width).toBeGreaterThan(340);
      // No word is alone on the last line.
      expect((await linesOf(sentence)).at(-1)!.length).toBeGreaterThan(8);
    } else {
      expect(await linesOf(heading)).toEqual([
        "沒有完全符合的資料集，",
        "以下 5 筆較為接近",
      ]);
      expect(title.width).toBeGreaterThan(340);
      expect(button.y).toBeGreaterThanOrEqual(title.y + title.height);
    }
    await expectNoSidewaysScroll(page);
  });
