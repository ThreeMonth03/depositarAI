import type { Page } from "@playwright/test";
import { expect, test } from "@playwright/test";

import type { TracePolicy } from "../src/api/endpoints";
import { privateAccess } from "./access-fixture";
import { sendAccess, serveAccess } from "./fixture-replies";

test.describe.configure({ mode: "parallel" });

// Classic scroll bars take up room, so they can move a page sideways.
test.use({ launchOptions: { ignoreDefaultArgs: ["--hide-scrollbars"] } });

const pages = {
  "/help": {
    "zh-TW": ["搜尋資料", "下載完整目錄"],
    en: ["Find data", "Download full catalog"],
    sections: [
      [
        "usage",
        "conditions",
        "no-results",
        "contents",
        "summary",
        "results",
        "page",
        "terms",
        "limits",
      ],
      ["catalog"],
    ],
  },
  "/privacy": {
    "zh-TW": ["重點摘要", "協助改進搜尋", "資料明細"],
    en: ["Key points", "Help improve search", "Details"],
    sections: [
      ["essentials", "records", "deletion", "connection", "processing"],
      ["test-records"],
      [
        "all-data",
        "search-events",
        "sessions",
        "search-links",
        "cookies",
        "quotas",
        "access-logs",
        "abuse-audit",
        "source-logs",
        "metrics",
        "country-counts",
      ],
    ],
  },
};
const paths = ["/help", "/privacy"] as const;
const locales = ["zh-TW", "en"] as const;
const devices = {
  desktop: { viewport: { width: 1440, height: 900 } },
  phone: { viewport: { width: 390, height: 844 }, isMobile: true },
};

const tabs = (page: Page) => page.locator(".page-tabs a");
const currentTab = (page: Page) =>
  page.locator('.page-tabs [aria-current="location"]');
const shownSections = (page: Page) =>
  page
    .getByRole("main")
    .getByRole("region")
    .evaluateAll((sections) =>
      sections.map((section) => section.getAttribute("aria-labelledby")),
    );

/** A heading that repeats its tab shows only there. */
async function expectInViewport(page: Page, section: string) {
  const heading = page.locator(`h2#${section}`);
  const isInTab = await heading.evaluate(({ classList }) =>
    classList.contains("named-by-tab"),
  );
  await expect(isInTab ? currentTab(page) : heading).toBeInViewport();
}

test.beforeEach(async ({ page }) => {
  await serveAccess(page);
});

for (const [device, options] of Object.entries(devices)) {
  test.describe(device, () => {
    test.use(options);

    for (const locale of locales) {
      test(`title, tabs and card have the same place on both pages in ${locale}`, async ({
        page,
      }) => {
        const layouts = [];
        for (const path of paths) {
          for (const [first] of pages[path].sections) {
            await page.goto(`${path}?lang=${locale}#${first}`);
            await expect(page.locator(`h2#${first}`)).toBeFocused();
            await expectInViewport(page, first);
            const [main, title, nav, card] = await Promise.all(
              ["main", "h1", ".page-tabs", ".page-card"].map(
                async (part) =>
                  (await page.locator(part).last().boundingBox())!,
              ),
            );
            layouts.push({
              left: [main.x, title.x, nav.x, card.x],
              width: [main.width, nav.width, card.width],
              titleTop: [title.y],
              gaps: [
                nav.y - title.y - title.height,
                card.y - nav.y - nav.height,
              ],
            });
            expect(
              await page.evaluate(() => document.documentElement.scrollWidth),
            ).toBe(
              await page.evaluate(() => document.documentElement.clientWidth),
            );
          }
        }
        const [{ left, width }] = layouts;
        const space = await page.evaluate(
          () => document.documentElement.clientWidth,
        );
        expect(Math.abs(left[0] * 2 + width[0] - space)).toBeLessThanOrEqual(1);
        if (device === "desktop") {
          expect(width[0]).toBe(736);
          expect(space).toBeLessThan(options.viewport.width);
        }
        for (const key of ["left", "width"] as const) {
          const values = layouts.flatMap((layout) => layout[key]);
          expect(
            Math.max(...values) - Math.min(...values),
            key,
          ).toBeLessThanOrEqual(1);
        }
        for (const layout of layouts)
          for (const key of ["titleTop", "gaps"] as const)
            for (const [index, value] of layout[key].entries())
              expect(
                Math.abs(value - layouts[0][key][index]),
                key,
              ).toBeLessThanOrEqual(1);
      });
    }

    for (const path of paths) {
      const { sections, "zh-TW": labels } = pages[path];
      const last = sections.length > 2 ? 2 : 0;

      test(`${path} opens each group by click, keyboard and address`, async ({
        page,
      }) => {
        await page.goto(path);
        await expect(page.getByRole("heading", { level: 1 })).toBeFocused();
        await expect(tabs(page)).toHaveText(labels);
        await expect(currentTab(page)).toHaveText(labels[0]);
        expect(await shownSections(page)).toEqual(sections[0]);

        for (const [index, [first]] of sections.entries()) {
          await page.keyboard.press("Tab");
          await expect(tabs(page).nth(index)).toBeFocused();
          await expect(tabs(page).nth(index)).toHaveCSS(
            "outline-style",
            "solid",
          );
          await page.keyboard.press("Enter");
          await expect(currentTab(page)).toHaveText(labels[index]);
          await expect(tabs(page).nth(index)).toBeFocused();
          await expect(page).toHaveURL(`${path}#${first}`);
          expect(await shownSections(page)).toEqual(sections[index]);
        }
        for (const index of sections.keys()) {
          await tabs(page).nth(index).click();
          await expect(currentTab(page)).toHaveText(labels[index]);
          expect(await shownSections(page)).toEqual(sections[index]);
        }
        for (const [index, group] of sections.entries())
          for (const section of group) {
            await page.goto("about:blank");
            await page.goto(`${path}#${section}`);
            const heading = page.locator(`h2#${section}`);
            await expect(heading).toBeFocused();
            await expect(heading).toHaveCSS("outline-style", "none");
            await expectInViewport(page, section);
            await expect(currentTab(page)).toHaveText(labels[index]);
          }
      });

      test(`${path} returns to the group before with Back`, async ({
        page,
      }) => {
        await page.setViewportSize({
          width: options.viewport.width,
          height: 500,
        });
        await page.goto(path);
        await tabs(page).nth(1).click();
        await tabs(page).nth(last).click();
        await expect(page).toHaveURL(`${path}#${sections[last][0]}`);
        await page.evaluate(() => {
          window.scrollTo(0, document.documentElement.scrollHeight);
        });
        await page.goBack();
        await expect(page).toHaveURL(`${path}#${sections[1][0]}`);
        await expect(currentTab(page)).toHaveText(labels[1]);
        await expect(currentTab(page)).toBeInViewport({ ratio: 1 });
        expect(await shownSections(page)).toEqual(sections[1]);
        await page.goBack();
        await expect(page).toHaveURL(path);
        await expect(currentTab(page)).toHaveText(labels[0]);
        await page.goForward();
        await expect(currentTab(page)).toHaveText(labels[1]);
      });

      test(`${path} does not add a step for the open tab`, async ({ page }) => {
        await page.goto(path);
        const steps = await page.evaluate(() => history.length);
        await tabs(page).first().click();
        await expect(page).toHaveURL(`${path}#${sections[0][0]}`);
        expect(await page.evaluate(() => history.length)).toBe(steps);
      });
    }
  });
}

test("the open tab keeps a mark of its own in forced colors", async ({
  page,
}) => {
  await page.emulateMedia({ forcedColors: "active" });
  await page.goto("/privacy");
  await expect(currentTab(page)).toHaveCSS("border-top-width", "3px");
  await expect(tabs(page).nth(1)).toHaveCSS("border-top-width", "1px");
});

test("Help keeps the same mark in the header, and its size", async ({
  page,
}) => {
  const help = page.getByRole("banner").getByRole("link", { name: "使用說明" });
  await page.goto("/help");
  await expect(help).toHaveCSS("border-top-width", "1px");
  const size = await help.boundingBox();
  await page.emulateMedia({ forcedColors: "active" });
  await expect(help).toHaveCSS("border-top-width", "3px");
  expect(await help.boundingBox()).toEqual(size);
  await page.goto("/privacy");
  await expect(help).toHaveCSS("border-top-width", "1px");
});

test("the tabs fit a small phone with text of 200%", async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 800 });
  for (const path of paths) {
    await page.goto(`${path}?lang=en`);
    await expect(currentTab(page)).toBeVisible();
    await page.addStyleTag({ content: "html { font-size: 200% }" });
    for (const tab of await tabs(page).all()) {
      await tab.scrollIntoViewIfNeeded();
      await expect(tab).toBeInViewport({ ratio: 1 });
    }
  }
});

test("a text link opens the closed group that holds the text", async ({
  page,
}) => {
  await page.goto("/privacy");
  await expect(currentTab(page)).toHaveText("重點摘要");
  const steps = await page.evaluate(() => history.length);
  // Following a text link finds text in the same way as the search box.
  await page.evaluate(() => {
    location.hash = "#:~:text=監控儀表板上的事件註記";
  });
  await expect(currentTab(page)).toHaveText("資料明細");
  await expect(page.getByText("監控儀表板上的事件註記")).toBeInViewport();
  await expect(page).toHaveURL("/privacy#all-data");
  expect(await shownSections(page)).toEqual(pages["/privacy"].sections[2]);
  expect(await page.evaluate(() => history.length)).toBe(steps + 1);
});

for (const path of paths)
  test(`${path} prints every group`, async ({ page }) => {
    await page.goto(path);
    await expect(currentTab(page)).toBeVisible();
    await page.emulateMedia({ media: "print" });
    expect(await shownSections(page)).toEqual(pages[path].sections.flat());
    for (const section of pages[path].sections.flat())
      await expect(page.locator(`h2#${section}`)).toBeVisible();
    await expect(page.locator(".page-tabs")).toBeHidden();
    await expect(page.getByRole("contentinfo")).toBeHidden();
    await expect(page.getByRole("banner").getByRole("button")).toBeHidden();
  });

for (const [chapter, address, section] of [
  ["privacy", "/privacy", "essentials"],
  ["test-records", "/privacy#test-records", "test-records"],
])
  test(`the old help address #${chapter} leads to the privacy page`, async ({
    page,
  }) => {
    await page.goto(`/help#${chapter}`);
    await expect(page).toHaveURL(address);
    await expect(page.locator(`h2#${section}`)).toBeVisible();

    await page.goto("/help?lang=en");
    await expect(currentTab(page)).toHaveText("Find data");
    await page.evaluate((hash) => {
      location.hash = hash;
    }, chapter);
    await expect(page).toHaveURL(
      address.replace("/privacy", "/privacy?lang=en"),
    );
    await expect(page.locator(`h2#${section}`)).toBeVisible();
  });

test("a tab stands in for a first heading with the same words", async ({
  page,
}) => {
  for (const locale of locales) {
    await page.goto(`/help?lang=${locale}`);
    for (const [index, name] of pages["/help"][locale].entries()) {
      await tabs(page).nth(index).click();
      const heading = page.getByRole("heading", { name, exact: true });
      // A screen reader still finds it, and an address still leads to it.
      await expect(heading).toHaveCSS("height", "1px");
      await expect(heading).toHaveCSS("clip-path", "inset(50%)");
      await expect(
        page.locator(".page-card h2:visible:not(.named-by-tab)"),
      ).toHaveCount(pages["/help"].sections[index].length - 1);
    }
    await page.emulateMedia({ media: "print" });
    await expect(page.locator(".named-by-tab").first()).toHaveCSS(
      "clip-path",
      "none",
    );
    await page.emulateMedia({ media: "screen" });
  }
  await page.goto("/privacy");
  await expect(page.locator("h2").first()).toBeVisible();
  await expect(page.locator(".named-by-tab")).toHaveCount(0);
});

// Links from outside name these. Each test above opens the sections of a page
// by their address, so no address may leave the list of its page.
test("both pages still have the addresses that they once had", () => {
  const known = {
    "/help": ["usage", "conditions", "limits", "catalog"],
    "/privacy": [
      "search-events",
      "sessions",
      "search-links",
      "test-records",
      "cookies",
      "quotas",
      "access-logs",
      "abuse-audit",
      "source-logs",
      "metrics",
      "country-counts",
    ],
  };
  for (const path of paths)
    expect(pages[path].sections.flat()).toEqual(
      expect.arrayContaining(known[path]),
    );
});

test("an address that changes while the page appears still counts", async ({
  page,
}) => {
  await page.addInitScript(() => {
    new MutationObserver((_, observer) => {
      if (!document.querySelector(".page-tabs")) return;
      observer.disconnect();
      location.hash = "#all-data";
    }).observe(document, { childList: true, subtree: true });
  });
  await page.goto("/privacy");
  await expect(page).toHaveURL("/privacy#all-data");
  await expect(currentTab(page)).toHaveText("資料明細");
});

test("the address of a section that this site lacks opens its group", async ({
  page,
}) => {
  const operator = { name: "Example Operator", email: "privacy@example.test" };
  const policy: TracePolicy = {
    available: false,
    consent_version: "search-trace-v4",
    retention_days: 3,
    operator,
    records: { raw_questions: false, addresses: false, monitoring: null },
    ai_services: { answer: null, scope: null },
    features: {
      ai_summary: true,
      catalog_file: true,
      public_entry: false,
      sharing: false,
    },
  };
  await page.route("**/trace-policy.json", (route) =>
    route.fulfill({ json: policy }),
  );
  for (const section of [
    "ai-services",
    "quotas",
    "abuse-audit",
    "metrics",
    "country-counts",
  ]) {
    await page.goto("/privacy");
    await expect(currentTab(page)).toHaveText("重點摘要");
    await page.goto(`/privacy#${section}`);
    await expect(currentTab(page)).toHaveText("資料明細");
    await expect(page.locator("h2#all-data")).toBeVisible();
    await expect(page.locator(`h2#${section}`)).toHaveCount(0);
  }
  // The rules for deleting are on the first tab.
  for (const old of ["/privacy#test-records", "/help#test-records"]) {
    await page.goto("about:blank");
    await page.goto(old);
    await expect(page).toHaveURL("/privacy#test-records");
    await expect(currentTab(page)).toHaveText("重點摘要");
    await expect(page.locator(".page-tabs a")).toHaveText([
      "重點摘要",
      "資料明細",
    ]);
    await expect(page.locator("h2#deletion")).toBeVisible();
  }
});

test("the privacy table keeps English words whole at 1280px", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  await page.goto("/privacy?lang=en#all-data");
  const headers = page.locator(".page-table:visible th[scope=row]");
  await expect(headers.first()).toBeVisible();
  await page.evaluate(() => document.fonts.ready);
  const broken = await headers.evaluateAll((cells) => {
    const range = document.createRange();
    return cells.flatMap((cell) => {
      const text = cell.querySelector("a")?.firstChild ?? cell.firstChild!;
      return Array.from(text.textContent!.matchAll(/[a-z]+/gi))
        .filter((match) => {
          range.setStart(text, match.index);
          range.setEnd(text, match.index + match[0].length);
          return range.getClientRects().length > 1;
        })
        .map(([word]) => word);
    });
  });
  expect(broken).toEqual([]);
});

test("a long contact link wraps inside the privacy page at 320px", async ({
  page,
}) => {
  await page.setViewportSize({ width: 320, height: 256 });
  await page.goto("/privacy?lang=en#deletion");
  const link = page.locator('.page-card a[href^="mailto:"]').first();
  await expect(link).toBeVisible();
  await link.evaluate((node) => {
    node.textContent = "contact".repeat(16);
  });
  expect(
    await link.evaluate((node) => node.getClientRects().length),
  ).toBeGreaterThan(1);
  expect(
    await page.evaluate(
      () =>
        document.documentElement.scrollWidth -
        document.documentElement.clientWidth,
    ),
  ).toBe(0);
  expect(
    await page
      .locator(".page-card")
      .evaluate((card) => card.scrollWidth <= card.clientWidth),
  ).toBe(true);
});

test("a late answer that removes the open section moves the focus to the title", async ({
  page,
}) => {
  let answer = () => {};
  const late = new Promise<void>((resolve) => {
    answer = resolve;
  });
  const policy: TracePolicy = {
    available: false,
    consent_version: "search-trace-v4",
    retention_days: 3,
    features: {
      ai_summary: true,
      catalog_file: false,
      public_entry: true,
      sharing: true,
    },
  };
  await page.route("**/api/access", async (route) => {
    await late;
    await sendAccess(route, { ...privateAccess, trace_policy: policy });
  });
  await page.goto("/help#catalog");
  await expect(page.locator("h2#catalog")).toBeFocused();
  answer();
  await expect(page.locator("h2#catalog")).toHaveCount(0);
  await expect(page.locator("h1#page-title")).toBeFocused();
  await expect(page.locator("h1#page-title")).toBeInViewport();
});

for (const [link, address, tab] of [
  ["用量與效能統計", "/privacy#metrics", "資料明細"],
  ["自願提供的搜尋紀錄", "/privacy#test-records", "協助改進搜尋"],
])
  test(`the table of all data leads to ${address}`, async ({ page }) => {
    await page.goto("/privacy#all-data");
    await page.getByRole("table").getByRole("link", { name: link }).click();
    await expect(page).toHaveURL(address);
    await expect(currentTab(page)).toHaveText(tab);
    await expect(page.locator(`h2#${address.split("#")[1]}`)).toBeInViewport();
    await page.goBack();
    await expect(currentTab(page)).toHaveText("資料明細");
  });
