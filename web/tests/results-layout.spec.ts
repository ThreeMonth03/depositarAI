import type { Locator, Page } from "@playwright/test";
import { expect, test } from "@playwright/test";

import type { Reply } from "../src/api/endpoints";
import { ask, composerReady, newSearch, searchEnded } from "./ask";
import {
  advance,
  fixture,
  reply,
  results,
  search as askForData,
} from "./english-fixture";

for (const failed of [true, false]) {
  test(`a name without another form shows a warning only on failure: ${failed}`, async ({
    page,
  }) => {
    await fixture(page, (route) =>
      reply(route, {
        ...results({ cards: [], relevant_count: null }),
        search_words: {
          your_words: "NASA",
          translation: null,
          also_looked_for: [],
          preferred_place: [],
          translation_unavailable: failed,
          missing_phrases: [],
        },
      }),
    );
    await page.goto("/?lang=en");
    await askForData(page, "NASA");
    await searchEnded(page, 1);
    await expect(page.locator(".message").last()).toContainText(
      failed ? "Part of the search didn’t work" : "No datasets match",
    );
    await expect(page.getByText(/couldn’t be translated/)).toHaveCount(
      failed ? 1 : 0,
    );
    await expect(
      page.getByRole("button", { name: "Try this search again" }),
    ).toHaveCount(failed ? 1 : 0);
  });
}

test("removing one pair edits the question and keeps the draft and filters", async ({
  page,
}) => {
  const question = 'Find "river study" in "CSV"';
  const gate = Promise.withResolvers<void>();
  let posts = 0;
  await fixture(page, async (route) => {
    posts++;
    await gate.promise;
    const empty = results({
      cards: [],
      relevant_count: null,
      filter_suggestions: [{ group: "time", count: 2 }],
    });
    empty.search_words = {
      your_words: "river study",
      translation: "河川調查",
      also_looked_for: [],
      preferred_place: [],
      translation_unavailable: false,
      missing_phrases: ["river study"],
    };
    await reply(route, empty);
  });
  await page.goto("/?lang=en");
  const sent = page.waitForRequest("**/api/turn");
  await askForData(page, question);
  await sent;
  const box = advance(page);
  await box.fill("Lake data");
  gate.resolve();
  const current = page.locator(".results").last();
  await expect(current.locator(".result-note")).toContainText(
    "Searched for “river study” and “河川調查”",
  );
  const button = current.getByRole("button", {
    name: "Remove quotation marks",
  });
  await page.getByRole("button", { name: "Edit this question" }).click();
  await box.fill(question + " since 2020 near Tainan");
  await button.press("Enter");
  await expect(box).toBeFocused();
  await expect(box).toHaveValue(
    'Find river study in "CSV" since 2020 near Tainan',
  );
  await expect(current.locator(".conditions")).toContainText("CSV");
  expect(posts).toBe(1);
  await page.getByRole("button", { name: /Edit draft/ }).click();
  await expect(box).toHaveValue("Lake data");
  await button.click();
  await expect(box).toHaveValue('Find river study in "CSV"');
  await page.getByRole("button", { name: /Edit draft/ }).click();
  await expect(box).toHaveValue("Lake data");
});

test("search words open under the filters and give the focus back", async ({
  page,
}) => {
  await page.setViewportSize({ width: 360, height: 800 });
  await fixture(page, (route) =>
    reply(route, {
      ...results({ applied_conditions: null }),
      search_words: {
        your_words: "river study",
        translation: "河川調查",
        also_looked_for: ["stream survey"],
        preferred_place: [],
        translation_unavailable: false,
        missing_phrases: ["river study"],
      },
    }),
  );
  await page.goto("/?lang=en");
  await askForData(page, '"river study"');
  await searchEnded(page, 1);
  await page.getByRole("button", { name: "Filters" }).press("Enter");
  const toggle = page.getByRole("button", { name: "Search words" });
  const card = page.locator(".result-card").first();
  const words = page.getByText("stream survey", { exact: true });
  await expect(page.getByText(/No title or description/)).toBeVisible();
  await expect(words).toBeHidden();
  await toggle.scrollIntoViewIfNeeded();
  const before = await card.boundingBox();
  await toggle.press("Enter");
  await expect(words).toBeVisible();
  await expect(page.getByText("河川調查", { exact: true })).toBeVisible();
  await expect(toggle).toHaveAttribute("aria-expanded", "true");
  await page.keyboard.press("Escape");
  await expect(words).toBeHidden();
  await expect(toggle).toBeFocused();
  expect(await card.boundingBox()).toEqual(before);
});

for (const width of [360, 1280]) {
  for (const method of ["mouse", "keyboard"]) {
    test(`the next search stays in view at ${width}px by ${method}`, async ({
      page,
    }) => {
      await page.setViewportSize({ width, height: 800 });
      await fixture(page, (route) => reply(route, results()));
      await page.goto("/?lang=en");
      const input = page.getByRole("textbox", {
        name: "Search or ask a follow-up",
      });
      const send = page.getByRole("button", { name: "Search", exact: true });
      await expect(input).toBeEnabled();
      for (const turn of [1, 2, 3]) {
        if (method === "mouse") {
          await input.click();
          await page.keyboard.insertText("River stations");
          await send.click();
        } else {
          await input.focus();
          await page.keyboard.insertText("River stations");
          await page.keyboard.press("Enter");
        }
        await expect(page.locator(".turn-heading")).toHaveCount(turn);
        const heading = page.locator(".turn-heading").last();
        await expect(heading).toBeFocused();
        await expect(heading).toHaveCSS("outline-style", "none");
        await searchEnded(page, turn);
        await expect(input).toBeInViewport({ ratio: 1 });
        await expect(send).toBeInViewport({ ratio: 1 });
        await expect(page.locator(".overview-text:visible")).toHaveCount(1);
        await expect(input).toBeInViewport({ ratio: 1 });
        await expect(send).toBeInViewport({ ratio: 1 });
      }
    });
  }
}

interface ShiftEntry extends PerformanceEntry {
  hadRecentInput: boolean;
  value: number;
  sources: {
    node: Node | null;
    previousRect: DOMRectReadOnly;
    currentRect: DOMRectReadOnly;
  }[];
}

function observeLayoutShifts() {
  // Layout entries always use the browser's clock, even after a clock jump.
  const now = performance.now.bind(performance);
  let start = 0;
  let shifts: {
    time: number;
    value: number;
    sources: ReturnType<typeof sources>;
  }[] = [];
  function sources(entry: ShiftEntry) {
    return entry.sources.flatMap(({ node, previousRect, currentRect }) => {
      if (!(node instanceof Element)) return [];
      return [
        {
          element: [node.localName, ...node.classList].join("."),
          dx: Math.round(currentRect.x - previousRect.x),
          dy: Math.round(currentRect.y - previousRect.y),
          area: Math.max(
            previousRect.width * previousRect.height,
            currentRect.width * currentRect.height,
          ),
          value: entry.value,
        },
      ];
    });
  }
  function record(entries: PerformanceEntry[]) {
    for (const entry of entries as ShiftEntry[]) {
      if (!entry.hadRecentInput && entry.startTime >= start) {
        shifts.push({
          time: entry.startTime,
          value: entry.value,
          sources: sources(entry),
        });
      }
    }
  }
  const observer = new PerformanceObserver((list) => record(list.getEntries()));
  observer.observe({ type: "layout-shift", buffered: true });
  return {
    reset() {
      start = now();
      shifts = [];
    },
    read() {
      record(observer.takeRecords());
      // CLS is the largest session window (1 s gap, 5 s maximum), per action.
      let cls = 0;
      let windowStart = -Infinity;
      let previous = -Infinity;
      let total = 0;
      for (const { time, value } of shifts) {
        if (time - previous >= 1000 || time - windowStart >= 5000) {
          windowStart = time;
          total = 0;
        }
        previous = time;
        total += value;
        cls = Math.max(cls, total);
      }
      const top_sources = shifts
        .flatMap((shift) => shift.sources)
        .sort((a, b) => b.value - a.value || b.area - a.area)
        .slice(0, 5)
        .map(({ element, dx, dy, value }) => ({ element, dx, dy, value }));
      return { cls, top_sources };
    },
  };
}

declare global {
  interface Window {
    headerHeights: number[];
    resultsLayoutShifts: ReturnType<typeof observeLayoutShifts>;
  }
}

async function settlePaint(page: Page) {
  await page.evaluate(
    () =>
      new Promise<void>((resolve) => {
        requestAnimationFrame(() => requestAnimationFrame(() => resolve()));
      }),
  );
}

const followUpDelay = 8_500;

function pause(ms: number) {
  return new Promise<void>((resolve) => setTimeout(resolve, ms));
}

for (const [viewport, size] of Object.entries({
  desktop: { width: 1280, height: 800 },
  mobile: { width: 390, height: 844 },
})) {
  test.describe(viewport, () => {
    const mobile = viewport === "mobile";
    test.use({ viewport: size, hasTouch: mobile, isMobile: mobile });

    test("keeps the results layout stable on first search and condition edit", async ({
      page,
    }) => {
      const activate = (control: Locator) =>
        mobile ? control.tap() : control.click();
      await page.addInitScript(
        `window.resultsLayoutShifts = (${observeLayoutShifts.toString()})();`,
      );
      await page.goto("/?lang=en");
      const composer = page.getByRole("textbox", {
        name: "Search or ask a follow-up",
      });
      const toolbar = page.getByRole("group", { name: "Edit search filters" });
      const panel = page.locator(".results:visible").last();
      const summary = panel.getByRole("region", { name: "AI summary" });
      const submit = page.getByRole("button", { name: "Search", exact: true });
      await expect(composer).toBeEnabled();
      // This choice comes with the access reply and moves the page on a phone.
      await expect(
        page.locator("header summary", { hasText: "Help improve search" }),
      ).toBeVisible();
      await page.evaluate(() => document.fonts.ready);

      // On the screen, because the page can also scroll to keep them there.
      const positions = () =>
        panel.evaluate((element) =>
          [".condition-tools", ".result-card"].map(
            (selector) =>
              element.querySelector(selector)!.getBoundingClientRect().top,
          ),
        );

      async function measure(flow: string, action: () => Promise<void>) {
        const nextOverview = Promise.withResolvers<void>();
        await page.route(
          "**/api/overview",
          async (route) => {
            await nextOverview.promise;
            await route.continue();
          },
          { times: 1 },
        );
        await settlePaint(page);
        await page.evaluate(() => window.resultsLayoutShifts.reset());
        let before: number[];
        try {
          await action();
          await expect(
            summary.getByText("Summarizing relevant datasets…"),
          ).toBeVisible();
          await expect(panel.locator(".result-card").first()).toBeVisible();
          // Deliver the real fixture overview after the recent-input window.
          await pause(650);
          // A short summary gives its rest back when no pointer is on the list.
          if (!mobile) await panel.locator(".result-note").hover();
          before = await positions();
        } finally {
          nextOverview.resolve();
        }
        await expect(summary.locator(".overview-text")).toBeVisible();
        await settlePaint(page);
        const reading = await page.evaluate(() =>
          window.resultsLayoutShifts.read(),
        );
        console.log(JSON.stringify({ viewport, flow, ...reading }));
        const after = await positions();
        for (const [index, element] of [
          "condition row",
          "first result",
        ].entries()) {
          expect
            .soft(
              Math.abs(after[index] - before[index]),
              `${flow} ${element} movement`,
            )
            .toBeLessThan(1);
        }
        expect
          .soft(reading.cls, `${flow}: ${JSON.stringify(reading.top_sources)}`)
          .toBeLessThanOrEqual(0.1);
      }

      await composer.fill("颱風路徑");
      await measure("first_search", () => activate(submit));
      const filters = toolbar.getByRole("button", { name: /^Filters/ });
      if (await filters.isVisible()) await activate(filters);
      const time = toolbar.getByRole("button", { name: "Period" });
      await activate(time);
      await toolbar.getByLabel("Start year").selectOption("2023");
      await measure("condition_edit", () =>
        activate(
          toolbar.getByRole("button", {
            name: "Apply and search",
            exact: true,
          }),
        ),
      );
    });

    for (const outcome of ["without_overview", "with_overview", "notice"]) {
      test(`keeps a delayed follow-up stable (${outcome})`, async ({
        page,
      }) => {
        const activate = (control: Locator) =>
          mobile ? control.tap() : control.click();
        await page.addInitScript(
          `window.resultsLayoutShifts = (${observeLayoutShifts.toString()})();`,
        );
        await page.goto("/?lang=en");
        const composer = page.getByRole("textbox", {
          name: "Search or ask a follow-up",
        });
        const submit = page.getByRole("button", {
          name: "Search",
          exact: true,
        });
        const replies = page.locator(".message.assistant");
        await composer.fill("颱風路徑");
        await activate(submit);
        await expect(replies.first().locator(".overview-text")).toBeVisible();
        await page.evaluate(() => document.fonts.ready);

        // Finish reading the first answer at the end of the conversation.
        await page.evaluate(() =>
          window.scrollTo(0, document.body.scrollHeight),
        );
        await expect(
          replies.first().locator(".result-card:visible").last(),
        ).toBeInViewport();
        await composer.fill(
          outcome === "notice"
            ? "請用目前的主題幫我想一個咖啡店名"
            : "颱風路徑 2024 年",
        );

        // The test server writes one summary at a time. Another test can
        // make it answer "busy", and then the page asks again.
        let overviews = 0;
        await page.route("**/api/overview", async (route) => {
          await pause(650);
          const response = await route.fetch();
          if (response.ok()) overviews++;
          await route.fulfill({ response });
        });
        const followUp = Promise.withResolvers<void>();
        await page.route(
          "**/api/turn",
          async (route) => {
            const [response] = await Promise.all([
              route.fetch(),
              followUp.promise,
            ]);
            if (outcome === "without_overview") {
              const body: Reply = await response.json();
              const search = body.result.search!;
              // Keep the fixture cards visible with no sources for a summary.
              body.result.comparison_visible_count = search.relevant_count!;
              search.relevant_count = 0;
              await route.fulfill({ response, json: body });
            } else {
              await route.fulfill({ response });
            }
          },
          { times: 1 },
        );

        await settlePaint(page);
        await page.evaluate(() => window.resultsLayoutShifts.reset());
        await page.clock.install();
        try {
          await activate(submit);
          const progress = page.locator(".search-progress");
          await expect(progress).toBeInViewport();
          await settlePaint(page);
          await page.clock.runFor(followUpDelay);
          await expect(progress.getByRole("timer")).toContainText(
            /Elapsed time: (?:[89]|\d{2,}) s/,
          );
          await progress.locator(".pulse").evaluate((pulse) => {
            for (const animation of pulse.getAnimations()) animation.finish();
          });
          // Chromium ignores shifts within 500 ms of the real click.
          await pause(650);
        } finally {
          followUp.resolve();
        }
        const latest = replies.nth(1);
        await expect(latest).toBeVisible({ timeout: followUpDelay + 7_000 });
        if (outcome === "notice") {
          await expect(latest.locator(".turn-notice")).toBeVisible();
          await expect(latest.locator(".results")).toHaveCount(0);
        } else {
          await expect(
            latest.locator(".result-card:visible").first(),
          ).toBeVisible();
        }
        if (outcome === "with_overview") {
          await expect(latest.locator(".overview-text")).toBeVisible();
        } else {
          await expect(latest.locator(".overview")).toHaveCount(0);
        }
        await settlePaint(page);
        const reading = await page.evaluate(() =>
          window.resultsLayoutShifts.read(),
        );
        const flow = `follow_up_${outcome}`;
        console.log(JSON.stringify({ viewport, flow, ...reading }));
        expect
          .soft(reading.cls, `${flow}: ${JSON.stringify(reading.top_sources)}`)
          .toBeLessThanOrEqual(0.1);
        expect(overviews).toBe(outcome === "with_overview" ? 1 : 0);
      });
    }

    test("keeps the Area editor still while the map loads", async ({
      page,
    }) => {
      const activate = (control: Locator) =>
        mobile ? control.tap() : control.click();
      await page.addInitScript(
        `window.resultsLayoutShifts = (${observeLayoutShifts.toString()})();`,
      );
      await page.goto("/?lang=en");
      const composer = page.getByRole("textbox", {
        name: "Search or ask a follow-up",
      });
      await composer.fill("颱風路徑");
      await activate(page.getByRole("button", { name: "Search", exact: true }));
      await expect(page.locator(".overview-text")).toBeVisible();
      const toolbar = page.getByRole("group", { name: "Edit search filters" });
      const filters = toolbar.getByRole("button", { name: /^Filters/ });
      if (await filters.isVisible()) await activate(filters);

      // Exercise both the lazy library and later basemap response.
      await page.route(
        /\/assets\/(?:map-search|map-canvas)-[^/]+\.js$/,
        async (route) => {
          await new Promise((resolve) => setTimeout(resolve, 650));
          await route.continue();
        },
      );
      await page.route(/\/basemap\.json-[^/]+\.gz$/, async (route) => {
        await new Promise((resolve) => setTimeout(resolve, 650));
        await route.continue();
      });
      await page.evaluate(() => window.resultsLayoutShifts.reset());
      await activate(toolbar.getByRole("button", { name: "Place" }));
      await expect(
        toolbar.getByRole("button", { name: "Draw area" }),
      ).toBeEnabled();
      await settlePaint(page);
      const reading = await page.evaluate(() =>
        window.resultsLayoutShifts.read(),
      );
      console.log(JSON.stringify({ viewport, flow: "map_open", ...reading }));
      expect(
        reading.cls,
        JSON.stringify(reading.top_sources),
      ).toBeLessThanOrEqual(0.1);
    });
  });
}

for (const locale of ["zh-TW", "en"] as const)
  test(`a question and a reload leave the header its height in ${locale}`, async ({
    page,
  }) => {
    await page.setViewportSize({ width: 360, height: 800 });
    await page.addInitScript(() => {
      window.headerHeights = [];
      const seen = new ResizeObserver(([entry]) => {
        const height = Math.round(entry!.borderBoxSize[0]!.blockSize);
        if (window.headerHeights.at(-1) !== height)
          window.headerHeights.push(height);
      });
      new MutationObserver(() => {
        for (const header of document.querySelectorAll(".site-header"))
          seen.observe(header);
      }).observe(document, { childList: true, subtree: true });
    });
    // Slow replies draw each state of the header.
    await page.route("**/api/{access,session}", async (route) => {
      await pause(150);
      await route.fallback();
    });
    await page.goto(`/?lang=${locale}`);
    await expect(page.locator(".trace-choice")).toBeVisible();
    await ask(page, locale === "en" ? "climate data" : "氣候資料");
    await expect(page.locator(".trace-choice")).toHaveCount(0);
    expect(await page.evaluate(() => window.headerHeights)).toHaveLength(1);
    await page.reload();
    await expect(newSearch(page, locale)).toBeVisible();
    await composerReady(page);
    expect(await page.evaluate(() => window.headerHeights)).toHaveLength(1);
  });

for (const viewport of [
  { width: 390, height: 844 },
  { width: 1440, height: 900 },
])
  test(`the list ends at the question box at ${viewport.width} px`, async ({
    page,
  }) => {
    await page.setViewportSize(viewport);
    await fixture(page, (route) => reply(route));
    await page.goto("/?lang=en");
    await askForData(page);
    await searchEnded(page, 1);
    await expect(page.locator(".overview-text")).toBeVisible();
    const box = (await page.locator(".composer").boundingBox())!;
    const bottom = box.y + box.height;
    // Put a title behind the lower edge of the box.
    const title = page.locator(".result-card h3").nth(1);
    await title.evaluate((element, y) => {
      const { top, height } = element.getBoundingClientRect();
      window.scrollBy(0, top + height / 2 - y);
    }, bottom);
    const below = {
      x: 0,
      y: bottom + 1,
      width: viewport.width,
      height: viewport.height - bottom - 1,
    };
    const hidden = await page.screenshot({ clip: below });
    await page.locator(".transcript").evaluate((list) => {
      list.style.visibility = "hidden";
    });
    expect(hidden.equals(await page.screenshot({ clip: below }))).toBe(true);
  });
