import AxeBuilder from "@axe-core/playwright";
import type { Locator, Page, Route, TestInfo } from "@playwright/test";
import { expect, test } from "@playwright/test";

import { MAX_QUERY_LENGTH } from "../src/search/question-texts";
import { privateAccess } from "./access-fixture";
import {
  composerReady,
  openDetails,
  searchEnded,
  submitWithEnter,
} from "./ask";
import { contrast, paletteColor } from "./color-contrast";
import { serveAccess } from "./fixture-replies";

test.describe.configure({ mode: "parallel" });
test.use({ launchOptions: { args: ["--disable-gpu"] } });

const query = (page: Page) => page.getByRole("textbox", { name: "搜尋或追問" });
const findMap = (page: Page) =>
  page.getByRole("form", { name: "地區", exact: true });
const mapTrigger = (page: Page) =>
  page.getByRole("button", { name: "地區", exact: true });
const summary = (page: Page) => page.getByRole("region", { name: "AI 摘要" });
const errorQuery = "找空氣品質資料";
const omittedAreaQuery = "只要附近的資料";
const offTopicQuery = "請用目前的主題幫我想一個咖啡店名";

async function startSearch(page: Page, text: string) {
  await submitWithEnter(page, text);
}

// The browser marks the focus only after a key, not after a click.
async function ask(page: Page, text: string) {
  const previous = await page.locator(".message.user").count();
  await startSearch(page, text);
  await searchEnded(page, previous + 1);
}

function holdResponse(page: Page, path: string) {
  let release!: () => void;
  const waiting = new Promise<void>((resolve) => {
    release = resolve;
  });
  const handler = async (route: Route) => {
    await waiting;
    await route.continue();
  };
  return {
    install: () => page.route(path, handler),
    remove: () => page.unroute(path, handler),
    release,
  };
}

async function audit(page: Page, state: string, info: TestInfo) {
  const axe = new AxeBuilder({ page });
  // The open menu lies over other buttons, which the state before has checked.
  if (state === "export menu") axe.include(".result-export");
  const { violations } = await axe
    .withTags([
      "wcag2a",
      "wcag2aa",
      "wcag21a",
      "wcag21aa",
      "wcag22a",
      "wcag22aa",
      "best-practice",
    ])
    .analyze();
  const failures = violations.flatMap(({ id, nodes }) =>
    nodes.map(({ target, failureSummary }) => ({ id, target, failureSummary })),
  );
  await info.attach(state, {
    contentType: "application/json",
    body: JSON.stringify(failures, null, 2),
  });
  expect.soft(failures, state).toEqual([]);
}

test.beforeEach(async ({ page, baseURL }) => {
  const origin = new URL(baseURL!).origin;
  await page.route(
    (url) => url.origin !== origin,
    (route) => route.abort(),
  );
  await serveAccess(page);
  await page.route("**/api/turn", (route) => {
    if (route.request().postDataJSON().query === errorQuery)
      return route.fulfill({
        status: 503,
        json: { error: { code: "public_entry_maintenance" } },
      });
    return route.fallback();
  });
});

async function visitStates(
  page: Page,
  inspect: (state: string) => Promise<void>,
) {
  await page.goto("/");
  await expect(query(page)).toBeEnabled();
  await inspect("home");

  await page
    .getByRole("banner")
    .getByRole("link", { name: "使用說明", exact: true })
    .click();
  await expect(page.getByRole("main", { name: "使用說明" })).toBeVisible();
  await inspect("help");
  await page.getByRole("link", { name: "返回搜尋" }).click();

  const turn = holdResponse(page, "**/api/turn");
  const overview = holdResponse(page, "**/api/overview");
  await turn.install();
  await overview.install();
  try {
    await startSearch(page, "颱風路徑");
    await expect(page.locator(".progress")).toContainText("正在處理你的搜尋");
    await inspect("loading");
    turn.release();
    await turn.remove();
    await expect(page.locator(".result-total")).toContainText("2 筆相關資料集");
    await inspect("results");

    await page.getByRole("button", { name: "看更多", exact: true }).click();
    await expect(page.getByRole("region", { name: "可能相關" })).toBeVisible();
    await inspect("weaker results expanded");

    overview.release();
    await expect(summary(page).getByRole("link")).toHaveCount(2);
    await inspect("AI summary with citations");
  } finally {
    turn.release();
    overview.release();
  }
  await page.locator(".result-export > summary").click();
  await expect(
    page.getByRole("button", { name: "下載清單（CSV）" }),
  ).toBeEnabled();
  await inspect("export menu");
  await page.keyboard.press("Escape");

  await summary(page)
    .getByRole("button", { name: "有幫助", exact: true })
    .click();
  await expect(summary(page).getByText("感謝你的回饋")).toBeVisible();
  await inspect("feedback");

  const more = page.locator(".filter-disclosure");
  if (await more.isVisible()) await more.click();
  await mapTrigger(page).click();
  await findMap(page).getByLabel("選擇縣市").selectOption({ label: "臺北市" });
  await expect(findMap(page).locator(".map-selection")).toBeVisible();
  await inspect("map open with an area selected");
  await findMap(page).getByRole("button", { name: "取消" }).click();

  await ask(page, omittedAreaQuery);
  await expect(page.locator(".result-notices").last()).toContainText(
    "未套用：附近",
  );
  await inspect("condition omission");

  await ask(page, offTopicQuery);
  await expect(
    page.getByText("這次沒有搜尋，因為這看起來不像在找資料"),
  ).toBeVisible();
  await inspect("off-topic");

  await startSearch(page, errorQuery);
  await composerReady(page);
  await expect(
    page.getByRole("button", { name: "重試這次搜尋" }),
  ).toBeVisible();
  await inspect("error");
}

function sizeFailures(page: Page) {
  return page
    .locator("a[href], button, input, textarea, select, summary")
    .evaluateAll((controls) => {
      function roomOf(target: Element) {
        const { width, height } = target.getBoundingClientRect();
        // The number of a source has more room than its text takes.
        const more = getComputedStyle(target, "::after");
        return {
          width: Math.max(width, parseFloat(more.width) || 0),
          height: Math.max(height, parseFloat(more.height) || 0),
        };
      }
      return controls.flatMap((control) => {
        if (!control.checkVisibility({ visibilityProperty: true })) return [];
        const target = control.matches(
          "input[type=checkbox], input[type=radio]",
        )
          ? (control.closest("label") ?? control)
          : control;
        const { width, height } = roomOf(target);
        if (width >= 24 && height >= 24) return [];
        return [
          {
            control:
              control.getAttribute("aria-label") ||
              control.textContent?.trim() ||
              control.outerHTML.slice(0, 100),
            width,
            height,
          },
        ];
      });
    });
}

async function checkStructure(page: Page, state: string) {
  await expect.soft(page.getByRole("banner"), state).toHaveCount(1);
  await expect.soft(page.getByRole("main"), state).toHaveCount(1);
  const levels = await page
    .getByRole("heading")
    .evaluateAll((headings) =>
      headings.map((heading) => Number(heading.tagName.slice(1))),
    );
  expect.soft(levels[0], state).toBe(1);
  expect
    .soft(
      levels.filter((level) => level === 1),
      state,
    )
    .toHaveLength(1);
  expect
    .soft(
      levels.filter(
        (level, index) => index > 0 && level > levels[index - 1] + 1,
      ),
      state,
    )
    .toEqual([]);
}

for (const colorScheme of ["light", "dark"] as const) {
  for (const width of [1440, 390]) {
    test(`axe audits search states at ${width}px in ${colorScheme} mode`, async ({
      page,
    }, info) => {
      test.setTimeout(90_000);
      await page.setViewportSize({ width, height: width === 1440 ? 900 : 844 });
      await page.emulateMedia({ colorScheme });
      await visitStates(page, async (state) => {
        // The sticky composer covers whatever happens to lie behind it. A
        // visitor scrolls, so judge the size of the targets without it.
        const composer = page.locator(".composer-area");
        await composer.evaluateAll((areas) => {
          for (const area of areas) area.style.position = "static";
        });
        await audit(page, state, info);
        await checkStructure(page, state);
        expect.soft(await sizeFailures(page), state).toEqual([]);
        await composer.evaluateAll((areas) => {
          for (const area of areas) area.style.position = "";
        });
      });
    });
  }

  test(`320px reflow and the 200% zoom viewport in ${colorScheme} mode`, async ({
    page,
  }) => {
    test.setTimeout(60_000);
    await page.emulateMedia({ colorScheme });
    await page.setViewportSize({ width: 320, height: 780 });
    // A 1440 x 900 CSS-pixel viewport at 200% browser zoom exposes 720 x 450.
    await visitStates(page, async (state) => {
      for (const width of [320, 720]) {
        await page.setViewportSize({
          width,
          height: width === 720 ? 450 : 780,
        });
        // Let resize observers update the layout and load any new fonts.
        const overflow = await page.evaluate(async () => {
          await new Promise(requestAnimationFrame);
          await document.fonts.ready;
          await new Promise(requestAnimationFrame);
          return (
            document.documentElement.scrollWidth -
            document.documentElement.clientWidth
          );
        });
        expect.soft(overflow, `${state} at ${width}px`).toBe(0);
        if (state === "help") {
          const nav = page.getByRole("navigation", { name: "本頁主題" });
          expect
            .soft(
              await nav.evaluate(
                (element) => element.scrollWidth - element.clientWidth,
              ),
            )
            .toBe(0);
        }
      }
      await page.setViewportSize({ width: 320, height: 780 });
    });
  });
}

async function tabTo(page: Page, target: Locator, reverse = false) {
  for (let step = 0; step < 35; step++) {
    await page.keyboard.press(reverse ? "Shift+Tab" : "Tab");
    if (await target.evaluate((element) => element === document.activeElement))
      return;
  }
  await expect(target).toBeFocused();
}

test("a focused result is clear of the composer at high zoom", async ({
  page,
}) => {
  await page.setViewportSize({ width: 320, height: 256 });
  await page.goto("/");
  await ask(page, "颱風路徑");
  const link = page.locator(".card-title a").first();
  const composer = page.locator(".composer-area");
  await expect(link).toBeVisible();
  await expect(composer).toHaveCSS("position", "static");
  await page.setViewportSize({ width: 390, height: 780 });
  await expect(page.locator(".turn-heading")).toBeFocused();
  await expect(composer).toBeInViewport({ ratio: 1 });
  await link.evaluate((element) => {
    element.scrollIntoView({ block: "end" });
    element.focus();
  });
  await expect(link).toBeFocused();
  await expect(composer).toHaveCSS("position", "static");
  await expect(composer).not.toBeInViewport();
  await query(page).focus();
  await expect(composer).toHaveCSS("position", "sticky");

  // A press brings the input back to where the button is.
  const card = page.locator(".result-card").first();
  await openDetails(card);
  // It says so as soon as the site has the report.
  const button = card.getByRole("button", { name: /回報不相關|已回報/ });
  await link.focus();
  await button.evaluate((element) => element.scrollIntoView({ block: "end" }));
  await expect(composer).toHaveCSS("position", "static");
  await button.click();
  await expect(button).toHaveAttribute("aria-disabled", "true");
  await expect(composer).toBeInViewport({ ratio: 1 });
});

async function expectFocusMark(element: Locator) {
  await expect(element).toBeFocused();
  await expect(element).toHaveCSS("outline-style", "solid");
  await expect(element).toHaveCSS("outline-width", "2px");
  await expect(element).toBeInViewport();
}

test("the first Tab skips to the box even with results", async ({ page }) => {
  await page.setViewportSize({ width: 720, height: 450 });
  await page.goto("/");
  await expect(query(page)).toBeEnabled();
  const skip = page.getByRole("link", { name: "跳到搜尋框" });
  await page.keyboard.press("Tab");
  await expectFocusMark(skip);
  await expect(skip).toHaveCSS("min-height", "44px");
  await page.keyboard.press("Enter");
  await expect(query(page)).toBeFocused();
  await page.keyboard.insertText("颱風路徑");
  await page.keyboard.press("Enter");
  await expect(page.locator(".turn-heading")).toBeFocused();
  await expect(page.locator(".result-total")).toBeInViewport();
  await query(page).fill("只要 CSV");
  await page.locator(".turn-heading").focus();
  await tabTo(page, skip, true);
  await expectFocusMark(skip);
  await page.keyboard.press("Enter");
  await expect(query(page)).toBeFocused();
  await expect(query(page)).toBeInViewport({ ratio: 1 });
  await expect(query(page)).toHaveValue("只要 CSV");
});

test("keyboard order, focus, disclosures and citations at 390px", async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/");
  await expect(query(page)).toBeEnabled();
  await page.keyboard.press("Tab");
  await expectFocusMark(page.getByRole("link", { name: "跳到搜尋框" }));
  await page.keyboard.press("Tab");
  const help = page
    .getByRole("banner")
    .getByRole("link", { name: "使用說明", exact: true });
  await expectFocusMark(help);
  await page.keyboard.press("Enter");
  const title = page.getByRole("heading", { name: "使用說明", exact: true });
  await expect(title).toBeFocused();
  await expect(title).toHaveCSS("outline-style", "none");
  await expect(title).toBeInViewport();
  await page.keyboard.press("Tab");
  await expectFocusMark(page.locator(".page-tabs a").first());
  await tabTo(page, page.getByRole("link", { name: "返回搜尋" }), true);
  await page.keyboard.press("Enter");
  await expectFocusMark(help);

  await tabTo(page, query(page));
  await page.keyboard.insertText("颱風路徑");
  await page.keyboard.press("Tab");
  await expectFocusMark(page.getByRole("button", { name: "送出搜尋" }));
  await page.keyboard.press("Enter");

  const turn = page.getByRole("heading", { name: /^搜尋結果/ });
  await expect(turn).toBeFocused();
  await expect(summary(page).getByRole("link")).toHaveCount(2);
  const citation = summary(page).getByRole("link").first();
  await expect(citation).toHaveAccessibleName(/^來源：第 1 筆「.+」$/);
  await page.keyboard.press("Tab");
  const go = page.getByRole("link", { name: "前往 AI 摘要" });
  await expectFocusMark(go);
  await page.keyboard.press("Tab");
  await expectFocusMark(citation);
  await page.keyboard.press("Shift+Tab");
  await page.keyboard.press("Enter");
  const titleOfSummary = summary(page).locator(".overview-title");
  await expectFocusMark(titleOfSummary);
  await page.keyboard.press("Tab");
  await expectFocusMark(citation);
  const cited = page.locator((await citation.getAttribute("href"))!);
  await page.keyboard.press("Enter");
  await expectFocusMark(cited);
  await page.keyboard.press("Tab");
  await expectFocusMark(cited.getByRole("heading").getByRole("link"));

  const back = cited.getByRole("link", { name: "回到 AI 摘要" });
  await tabTo(page, back);
  await expectFocusMark(back);
  await page.keyboard.press("Enter");
  await expectFocusMark(citation);

  const exportTrigger = page.locator(".result-export > summary");
  await tabTo(page, exportTrigger);
  await page.keyboard.press("Enter");
  await expect(page.locator(".result-export")).toHaveJSProperty("open", true);
  for (const name of ["複製搜尋連結", "複製摘要與來源", "下載清單（CSV）"]) {
    await page.keyboard.press("Tab");
    await expectFocusMark(page.getByRole("button", { name }));
  }
  await page.keyboard.press("Escape");
  await expectFocusMark(exportTrigger);
  await expect(page.locator(".result-export")).toHaveJSProperty("open", false);

  const more = page.getByRole("button", { name: /^篩選/ });
  await tabTo(page, more);
  await expect(more).toHaveAttribute("aria-expanded", "false");
  await page.keyboard.press("Enter");
  await expect(more).toHaveAttribute("aria-expanded", "true");
  const format = page.getByRole("button", { name: "格式", exact: true });
  await tabTo(page, format);
  await page.keyboard.press("Enter");
  await expect(format).toHaveAttribute("aria-expanded", "true");
  await expect(page.getByRole("combobox", { name: /^格式條件/ })).toBeFocused();
  await page.keyboard.press("Escape");
  await expectFocusMark(format);
  await expect(format).toHaveAttribute("aria-expanded", "false");
  await page.keyboard.press("Escape");
  await expectFocusMark(more);
  await expect(more).toHaveAttribute("aria-expanded", "false");

  const weaker = page.locator(".more-results-toggle");
  await tabTo(page, weaker);
  await expect(weaker).toHaveAttribute("aria-expanded", "false");
  await page.keyboard.press("Space");
  await expect(weaker).toHaveAttribute("aria-expanded", "true");
  await expectFocusMark(weaker);
  await page.keyboard.press("Space");
  await expect(weaker).toHaveAttribute("aria-expanded", "false");
  await tabTo(page, more, true);
  await page.keyboard.press("Enter");
  await tabTo(page, mapTrigger(page));
  await page.keyboard.press("Enter");
  await expect(mapTrigger(page)).toHaveAttribute("aria-expanded", "true");
  await expect(findMap(page)).toBeVisible();
  const county = findMap(page).getByRole("combobox", { name: "選擇縣市" });
  await tabTo(page, county);
  await page.keyboard.press("End");
  await expect(findMap(page).getByRole("status")).toContainText("已選取範圍：");
  const lastInput = findMap(page).getByRole("spinbutton", { name: "北界緯度" });
  await tabTo(page, lastInput);
  await page.keyboard.press("Tab");
  await expectFocusMark(
    findMap(page).getByRole("button", { name: "預覽座標" }),
  );
  await page.keyboard.press("Escape");
  await expectFocusMark(mapTrigger(page));
  await expect(mapTrigger(page)).toHaveAttribute("aria-expanded", "false");
});

test("new results, condition omissions and errors update live semantics once per turn", async ({
  page,
}) => {
  await page.goto("/");
  const readChanges = await page.evaluateHandle(() => {
    const updates = { turns: [] as string[], alerts: [] as string[] };
    const region = document.querySelector(".turn-announcement")!;
    const remember = () => {
      const turn = region.textContent?.trim();
      if (turn && turn !== "正在處理你的搜尋") updates.turns.push(turn);
    };
    new MutationObserver(remember).observe(region, {
      subtree: true,
      characterData: true,
      childList: true,
    });
    const alert = document.querySelector('[role="alert"]')!;
    new MutationObserver(() => {
      if (alert.textContent) updates.alerts.push(alert.textContent);
    }).observe(alert, { subtree: true, characterData: true, childList: true });
    return updates;
  });
  const alert = page.getByRole("alert");
  await expect(alert).toBeEmpty();
  await expect(page.locator(".turn-announcement")).toHaveAttribute(
    "aria-live",
    "polite",
  );
  await expect(page.locator(".turn-announcement")).toHaveAttribute(
    "aria-atomic",
    "true",
  );

  await ask(page, "颱風路徑");
  await expect(page.getByRole("heading", { name: /^搜尋結果/ })).toBeFocused();
  await expect(summary(page).getByRole("link")).toHaveCount(2);
  await expect(summary(page)).not.toHaveAttribute("aria-live");
  await summary(page)
    .getByRole("button", { name: "有幫助", exact: true })
    .click();
  await expect(summary(page).getByRole("status")).toHaveText("感謝你的回饋");
  await ask(page, omittedAreaQuery);
  await expect(
    page.getByRole("heading", { name: /^搜尋結果/ }).last(),
  ).toBeFocused();
  await ask(page, offTopicQuery);
  await expect(page.getByRole("heading", { name: "回覆" })).toBeFocused();
  await startSearch(page, errorQuery);
  await composerReady(page);
  await expectFocusMark(page.getByRole("button", { name: "重試這次搜尋" }));

  await expect(alert).toHaveText("搜尋服務暫時無法使用，請稍後再試。");
  await expect(alert.getByRole("button")).toHaveCount(0);
  expect(await readChanges.jsonValue()).toEqual({
    turns: [
      "搜尋完成，2 筆相關資料集。",
      expect.stringMatching(/^搜尋完成，.+未套用：附近。$/),
      "已有新的回覆。",
    ],
    alerts: ["搜尋服務暫時無法使用，請稍後再試。"],
  });
});

async function textContrast(control: Locator) {
  await expect(control).toBeVisible();
  const { color, background } = await control.evaluate((element) => ({
    color: getComputedStyle(element).color,
    background: getComputedStyle(element).backgroundColor,
  }));
  expect(contrast(color, background)).toBeGreaterThanOrEqual(4.5);
}

/** The words of a card stand on its surface, whatever their colour. */
async function cardContrast(card: Locator) {
  const surface = await card.evaluate(
    (node) => getComputedStyle(node).backgroundColor,
  );
  const words = card.locator(
    ".card-rank, .card-title a, .card-facts, .pill, dt, .text-action",
  );
  const colors = await words.evaluateAll((nodes) =>
    nodes.map((node) => getComputedStyle(node).color),
  );
  expect(new Set(colors).size).toBeGreaterThan(1);
  for (const color of colors)
    expect(contrast(color, surface)).toBeGreaterThanOrEqual(4.5);
}

for (const colorScheme of ["light", "dark"] as const) {
  test(`chip, filter and focused map zoom contrast in ${colorScheme} mode`, async ({
    page,
  }) => {
    await page.emulateMedia({ colorScheme });
    await page.goto("/");
    await ask(page, "颱風路徑");
    await page.getByRole("button", { name: "看更多", exact: true }).click();
    const section = page.getByRole("region", { name: "可能相關" });
    await expect(section.locator(".result-card")).toHaveCount(3);
    await openDetails(section.locator(".result-card").first());
    await cardContrast(section.locator(".result-card").first());
    await ask(page, "只要 CSV");
    const control = page.getByRole("button", {
      name: "修改條件：CSV",
      exact: true,
    });
    await textContrast(
      page.locator(".condition-chip").filter({ has: control }),
    );
    await expect(control).toHaveAccessibleName("修改條件：CSV");

    const pill = page.getByRole("button", { name: "時間", exact: true });
    const { border, canvas, tint } = await pill.evaluate((element) => {
      const style = getComputedStyle(element);
      const root = getComputedStyle(document.documentElement);
      // Resolve the actual RGB values, including when design tokens change.
      const swatch = document.createElement("span");
      swatch.style.background = root.getPropertyValue("--tint");
      document.body.append(swatch);
      const swatchColor = getComputedStyle(swatch).backgroundColor;
      swatch.remove();
      return {
        border: style.borderTopColor,
        canvas: getComputedStyle(document.body).backgroundColor,
        tint: swatchColor,
      };
    });
    expect(contrast(border, canvas)).toBeGreaterThanOrEqual(3);
    expect(contrast(border, tint)).toBeGreaterThanOrEqual(3);

    await mapTrigger(page).click();
    const zoom = findMap(page).getByRole("button", { name: "放大地圖" });
    await zoom.focus();
    await textContrast(zoom);
    await findMap(page)
      .getByLabel("選擇縣市")
      .selectOption({ label: "臺北市" });
    const selection = findMap(page).locator(".map-selection").first();
    const { fill, opacity, water, zoomBorder } = await selection.evaluate(
      (shape) => {
        const paint = getComputedStyle(shape);
        const viewport = shape.closest(".map-viewport")!;
        const zoomBar = viewport.querySelector(".leaflet-bar")!;
        return {
          fill: paint.fill,
          opacity: Number(paint.fillOpacity),
          water: getComputedStyle(viewport).backgroundColor,
          zoomBorder: getComputedStyle(zoomBar).borderTopColor,
        };
      },
    );
    const channels = fill.match(/\d+/g)!.map(Number);
    const mixed = water
      .match(/\d+/g)!
      .map((value, index) =>
        Math.round(Number(value) * (1 - opacity) + channels[index] * opacity),
      );
    const background = `rgb(${mixed.join(", ")})`;
    expect(contrast(zoomBorder, background)).toBeGreaterThanOrEqual(3);
  });
}

test("reduced motion stops the loading pulse and map animation", async ({
  page,
}) => {
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.goto("/");
  const turn = holdResponse(page, "**/api/turn");
  await turn.install();
  try {
    await startSearch(page, "颱風路徑");
    const pulse = page.locator(".progress .pulse");
    await expect(pulse).toHaveCSS("animation-name", "none");
    await page.emulateMedia({ reducedMotion: "no-preference" });
    await expect(pulse).not.toHaveCSS("animation-name", "none");
    await expect(pulse).toHaveCSS("animation-iteration-count", "3");
    await page.emulateMedia({ reducedMotion: "reduce" });
  } finally {
    turn.release();
  }
  await composerReady(page);
  await mapTrigger(page).press("Enter");
  const zoom = findMap(page).getByRole("button", { name: "放大地圖" });
  const ready = findMap(page).getByRole("button", { name: "框選範圍" });
  await expect(ready).toBeEnabled();
  const map = findMap(page).getByRole("region", { name: "搜尋範圍地圖" });
  const pane = map.locator(".leaflet-overlay-pane svg").first();
  const path = pane.locator("path[d]:not([d='M0 0'])").first();
  const before = await path.getAttribute("d");
  await zoom.press("Space");
  await expect.poll(() => path.getAttribute("d")).not.toBe(before);
  await expect(map).not.toHaveClass(/leaflet-zoom-anim\b/);
  const position = await pane.getAttribute("viewBox");
  await map.press("ArrowRight");
  await expect.poll(() => pane.getAttribute("viewBox")).not.toBe(position);
  await expect(map).not.toHaveClass(/leaflet-pan-anim\b/);
});

test("recording disclosure returns focus on Escape", async ({ page }) => {
  await serveAccess(page, {
    ...privateAccess,
    trace_policy: {
      available: true,
      consent_version: "search-trace-v3",
      consent_versions: ["search-trace-v3", "search-trace-v4"],
      retention_days: 14,
    },
  });
  await page.goto("/");
  const disclosure = page.locator(".trace-choice");
  const trigger = disclosure.locator("summary");
  await expect(trigger).toBeVisible();
  await page.keyboard.press("Tab");
  await page.keyboard.press("Tab");
  await expectFocusMark(trigger);
  await page.keyboard.press("Enter");
  await expect(disclosure).toHaveJSProperty("open", true);
  await page.keyboard.press("Tab");
  await expect(disclosure.getByRole("checkbox")).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(disclosure).toHaveJSProperty("open", false);
  await expectFocusMark(trigger);
});

test("the empty composer leaves Stop waiting clear at 200% text", async ({
  page,
}) => {
  await page.setViewportSize({ width: 320, height: 640 });
  await page.goto("/?lang=en");
  await page.addStyleTag({ content: "html { font-size: 200% }" });
  await page.route("**/api/turn", () => {});
  const box = page.getByRole("search").getByRole("textbox");
  await box.fill("River");
  await expect(page.getByRole("search").getByRole("button")).toBeEnabled();
  await box.press("Enter");
  const stop = page.getByRole("button", { name: "Stop waiting" });
  await expect(stop).toBeInViewport();
  await expect(box).toHaveValue("");
  await expect
    .poll(() =>
      stop.evaluate(
        (button) =>
          button.getBoundingClientRect().bottom <=
          document.querySelector(".composer-area")!.getBoundingClientRect().top,
      ),
    )
    .toBe(true);
});

const places = {
  "zh-TW": {
    main: "主選單",
    about: "關於本站",
    help: "使用說明",
    language: "English",
    box: "搜尋或追問",
  },
  en: {
    main: "Main",
    about: "About this site",
    help: "Help",
    language: /中文/,
    box: "Search or ask a follow-up",
  },
};
const dataset = "/dataset/00000000-0000-0000-0000-000000000001";

/** The link to the page itself looks like every other chosen control. */
async function checkCurrent(page: Page, link: Locator, isCurrent: boolean) {
  if (isCurrent) await expect(link).toHaveAttribute("aria-current", "page");
  else await expect(link).not.toHaveAttribute("aria-current");
  const [fill, line] = isCurrent
    ? ["--tint", "--accent"]
    : ["--surface", "--line-strong"];
  for (const colorScheme of ["dark", "light"] as const) {
    await page.emulateMedia({ colorScheme });
    const background = await paletteColor(page, fill);
    await expect(link).toHaveCSS("background-color", background);
    const border = await paletteColor(page, line);
    await expect(link).toHaveCSS("border-color", border);
    await expect(link).toHaveCSS("border-width", "1px");
  }
}

/** Where the parts of the header stand, and the gaps between its links. */
const headerRow = (page: Page) =>
  page.evaluate(() => {
    const shown = (selector: string) =>
      [...document.querySelectorAll(selector)]
        .map((part) => part.getBoundingClientRect())
        .filter(({ height }) => height);
    const links = shown(".header-actions > :not(.sr-only)");
    const root = document.documentElement;
    return {
      extra: root.scrollWidth - root.clientWidth,
      middles: shown(".site-header :is(a, summary, button.locale-toggle)").map(
        ({ top, height }) => Math.round(top + height / 2),
      ),
      gaps: links
        .slice(1)
        .map(({ left }, i) => Math.round(left - links[i].right))
        .filter((gap) => gap >= 0),
    };
  });

for (const [locale, names] of Object.entries(places))
  test(`Help and the other links have the same places on every page (${locale})`, async ({
    page,
  }) => {
    await serveAccess(page);
    for (const path of ["/", "/help", "/privacy", dataset]) {
      await page.goto(`${path}?lang=${locale}`);
      const { main, about, help, language } = names;
      const menu = page
        .getByRole("banner")
        .getByRole("navigation", { name: main, exact: true });
      const link = page.getByRole("link", { name: help, exact: true });
      await expect(link).toHaveCount(1);
      const isHelp = path === "/help";
      await expect(link).toHaveAttribute(
        "href",
        `/help?lang=${locale}${isHelp ? "#usage" : ""}`,
      );
      await checkCurrent(page, link, isHelp);
      await expect(menu.locator("[aria-current]")).toHaveCount(isHelp ? 1 : 0);
      const items = menu.locator(":scope > :is(a, button)");
      await expect(items.nth(-2)).toHaveAccessibleName(help);
      await expect(items.last()).toHaveAccessibleName(language);
      const links = page.getByRole("contentinfo").getByRole("link");
      await expect(links).toHaveCount(3);
      await expect(
        page
          .getByRole("contentinfo")
          .getByRole("navigation", { name: about, exact: true })
          .getByRole("link"),
      ).toHaveCount(3);
      for (const width of [320, 360, 375, 768, 1280]) {
        await page.setViewportSize({ width, height: 800 });
        const { extra, middles, gaps } = await headerRow(page);
        expect(extra, `${path} on ${width} pixels`).toBe(0);
        expect(
          [...new Set(gaps)],
          `${path} on ${width} pixels: ${gaps.join()}`,
        ).toEqual([width > 320 ? 8 : 4]);
        // The home page also has the choice about records there.
        if (path !== "/" || width > 320)
          expect(
            new Set(middles).size,
            `${path} on ${width} pixels: ${middles.join()}`,
          ).toBe(1);
      }
    }
  });

for (const [locale, { box }] of Object.entries(places))
  test(`the question box has a label of its own (${locale})`, async ({
    page,
  }) => {
    await serveAccess(page);
    await page.goto(`/?lang=${locale}`);
    const field = page.getByRole("search").getByRole("textbox");
    await expect(field).toHaveAccessibleName(box);
    expect(
      await field.evaluate((element: HTMLTextAreaElement) =>
        [...element.labels].map((label) => label.textContent),
      ),
    ).toEqual([box]);
    // Only a screen reader needs it beside the placeholder.
    await expect(page.locator("label[for=search-input]")).toHaveCSS(
      "clip-path",
      "inset(50%)",
    );
    await field.fill("a".repeat(MAX_QUERY_LENGTH + 1));
    await expect(field).toHaveAccessibleName(box);
    const error = page.locator("#query-length-error");
    await expect(field).toHaveAccessibleDescription(await error.innerText());
    await field.fill("a");
    await expect(field).toHaveAccessibleDescription("");
  });
