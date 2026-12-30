import { execFileSync } from "node:child_process";

import type { Page } from "@playwright/test";
import { expect, test } from "@playwright/test";

import type { PublicSite } from "../src/generated/public-types";
import english from "../src/locale-en";
import chinese from "../src/locale-zh-tw";
import {
  createResultExport,
  serializeResultExport,
} from "../src/search/export";
import { privateAccess } from "./access-fixture";
import { ask, submitWithEnter } from "./ask";
import {
  conditions,
  fixture,
  reply,
  results,
  sampleCards,
} from "./english-fixture";
import { sendAccess, serveAccess } from "./fixture-replies";
import { observeLateReply } from "./late-reply";

const site: PublicSite = {
  address: "https://open.example.org/data",
  name: { zh: "開放資料", en: "Open Data" },
  title: "City Search",
};
// Help covers the search page, which keeps its own header and footer.
const catalogLink = (page: Page) =>
  page.locator(".site-footer .explore:visible");

test("no text names our site where another one belongs", () => {
  for (const [texts, name] of [
    [english, site.name.en],
    [chinese, site.name.zh],
  ] as const) {
    const other = JSON.stringify(texts(name, site.title!));
    expect(other).toContain(name);
    expect(other).toContain(site.title);
    expect(other).not.toContain("depositar");
  }
});

test("the page names our site before the website answers", async ({ page }) => {
  let answer = () => {};
  const answered = new Promise<void>((resolve) => (answer = resolve));
  await page.route("**/api/access", async (route) => {
    await answered;
    await sendAccess(route, privateAccess);
  });
  await page.goto("/?lang=en");
  for (const step of [answer, () => {}]) {
    await expect(page.locator(".home-subtitle")).toHaveText(
      "Describe the research data you need in one sentence.",
    );
    await expect(catalogLink(page)).toHaveText("Explore depositar ↗");
    await expect(catalogLink(page)).toHaveAttribute(
      "href",
      "https://data.depositar.io",
    );
    step();
    await expect(page.getByRole("textbox")).toBeEnabled();
  }
});

test("the first HTML names the catalog before access", async ({ page }) => {
  await page.route("**/api/access", () => {});
  await page.route("**/?lang=en", async (route) => {
    const response = await route.fetch();
    const fields = {
      title: site.title,
      address: site.address,
      "name.zh": site.name.zh,
      "name.en": site.name.en,
      "description.zh": "搜尋資料",
      "description.en": "Find data",
      logo: "/assets/site-12345678.png",
      "examples.0.zh": "近五年的借閱統計",
      "examples.0.en": "Loans in the last five years",
    };
    let body = await response.text();
    for (const [key, value] of Object.entries(fields)) {
      const data = JSON.stringify(value).replaceAll('"', "&quot;");
      body = body.replace(
        `<!-- site:${key} -->`,
        `<meta name="site" data-key="${key}" content="${data}">`,
      );
    }
    await route.fulfill({ response, body });
  });
  await page.goto("/?lang=en");
  await expect(page.locator(".home-title")).toHaveText(site.title!);
  await expect(page.locator(".brand-mark img").first()).toHaveAttribute(
    "src",
    "/assets/site-12345678.png",
  );
  await expect(catalogLink(page)).toHaveAttribute("href", site.address);
  await expect(page.locator('meta[name="description"]')).toHaveAttribute(
    "content",
    "Find data",
  );
  const examples = page.locator(".examples").getByRole("button");
  await expect(examples).toHaveText(["Loans in the last five years"]);
  await page.getByRole("button", { name: "Switch to Chinese, 中文" }).click();
  await expect(examples).toHaveText(["近五年的借閱統計"]);
});

test("Zebra Library names every page before access", async ({
  browser,
  baseURL,
}) => {
  const pages = JSON.parse(
    execFileSync("python3", ["-B", "-m", "tests.support.zebra"], {
      cwd: "..",
      env: { ...process.env, PYTHONPATH: "src" },
      encoding: "utf8",
    }),
  );
  const ours = /depositar/i;
  for (const html of [pages["index.html"], pages["404.html"]]) {
    expect(html).not.toMatch(/\p{Script=Han}/u);
  }
  const home = pages["index.html"];
  expect(home).toContain('href="https://catalog.example.org"');
  expect(home).not.toContain('href="https://data.depositar.io"');
  expect(home).toContain('property="og:locale" content="en_US"');
  expect(pages["index.html"]).toContain(
    'property="og:locale:alternate" content="zh_TW"',
  );
  expect(pages["index.html"]).toContain('content="Zebra Library logo"');
  for (const html of [...pages.entry, ...pages.office, pages["404.html"]]) {
    expect(html).toContain("Zebra Library");
    expect(html).not.toMatch(ours);
  }
  expect(pages[".well-known/security.txt"]).not.toMatch(ours);
  const time = "2026-12-01T00:00:00Z";
  const exportData = createResultExport(
    {
      version: 1,
      context_used: {
        reference_date: "2026-12-01",
        reference_time: time,
        timezone: "UTC",
      },
      result: results({
        cards: sampleCards(2).map((card, index) => ({
          ...card,
          rank: index + 1,
          metadata_modified: time,
        })),
        parsed_conditions: conditions,
      }),
    },
    10,
    time,
  );
  expect(exportData).not.toBeNull();
  for (const format of ["csv", "json"] as const) {
    expect(serializeResultExport(exportData!, format).filename).not.toMatch(
      ours,
    );
  }
  for (const javaScriptEnabled of [false, true]) {
    const context = await browser.newContext({
      baseURL,
      javaScriptEnabled,
      locale: "fr",
    });
    await context.route("**/*", async (route) => {
      const { pathname } = new URL(route.request().url());
      const body = ["/", "/help", "/privacy"].includes(pathname)
        ? pages["index.html"]
        : pathname === "/missing"
          ? pages["404.html"]
          : undefined;
      if (!body) return route.fallback();
      return route.fulfill({
        status: pathname === "/missing" ? 404 : 200,
        contentType: "text/html; charset=utf-8",
        body,
      });
    });
    await context.route("**/api/access", () => {});
    const page = await context.newPage();
    for (const path of ["/", "/help", "/privacy", "/missing"]) {
      await page.goto(path);
      await expect(page).toHaveTitle(/Zebra Library/);
      if (path !== "/missing") {
        await expect(page.locator('meta[property="og:title"]')).toHaveAttribute(
          "content",
          "Zebra Library",
        );
        if (javaScriptEnabled) {
          // Once on each page: in the header, or large in the middle.
          await expect(page.locator(".brand-mark:visible")).toHaveText(
            "Zebra Library",
          );
          await expect(catalogLink(page)).toHaveAttribute(
            "href",
            "https://catalog.example.org",
          );
          await expect(page.locator(".examples")).toHaveCount(0);
        }
      }
      expect(await page.title()).not.toMatch(ours);
      expect(await page.locator("head").innerHTML()).not.toMatch(ours);
      expect(await page.locator("body").innerText()).not.toMatch(ours);
    }
    await context.close();
  }
});

test("a refused question can be edited or searched, not the one before it", async ({
  page,
}) => {
  const sent: string[] = [];
  await fixture(page, (route) => {
    sent.push(route.request().postDataJSON().query);
    if (sent.length !== 2) return reply(route);
    return reply(route, {
      ...results(),
      status: "rejected",
      search: null,
      message: { code: "off_topic", params: {} },
      search_anyway: "a".repeat(64),
    });
  });
  await serveAccess(page, { ...privateAccess, site });
  await page.goto("/?lang=en");
  await expect(page.locator(".home-title")).toHaveText(site.title!);
  const input = page.getByRole("textbox");
  await ask(page, "rivers");
  await submitWithEnter(page, "Name a café");
  await page.getByRole("button", { name: "Edit your question" }).click();
  await expect(input).toHaveValue("Name a café");
  await page.getByRole("button", { name: "Search for “Name a café”" }).click();
  await expect(page.locator(".message.assistant")).toHaveCount(3);
  expect(sent).toEqual(["rivers", "Name a café", "Name a café"]);
});

test("the page takes over another site that the website names", async ({
  page,
}) => {
  const [first, second] = sampleCards(2);
  const cards = [
    {
      ...first,
      title: "Bridges",
      url: `${site.address}/dataset/bridges`,
      organization_title: "",
    },
    {
      ...second,
      title: "Rivers",
      url: "https://data.depositar.io/dataset/rivers",
    },
  ];
  await fixture(page, (route) =>
    reply(route, results({ cards, relevant_count: 2 })),
  );
  await serveAccess(page, { ...privateAccess, site });
  await page.goto("/?lang=en");
  await expect(page.locator(".home-subtitle")).toHaveText(
    "Describe the research data you need in one sentence.",
  );
  await expect(catalogLink(page)).toHaveText("Explore Open Data ↗");
  await expect(catalogLink(page)).toHaveAttribute("href", site.address);
  const heading = page.getByRole("heading", { level: 1 });
  await expect(heading).toHaveText("City Search");
  await expect(page).toHaveTitle("City Search");

  await submitWithEnter(page, "bridges");
  const shown = page.locator(".result-card");
  await expect(shown).toHaveCount(2);
  await expect(page.getByRole("link", { name: "City Search home" })).toHaveText(
    "City Search",
  );
  await expect(
    shown.first().getByRole("link", { name: "Bridges", exact: true }),
  ).toHaveAttribute("href", cards[0].url);
  await expect(shown.first()).toContainText("Open Data");
  await expect(shown.last()).toContainText("Rivers");
  await expect(
    shown.last().getByRole("link", { name: "Rivers", exact: true }),
  ).toHaveCount(0);

  await expect(heading).toHaveText("City Search");

  await page.getByRole("button", { name: "Switch to Chinese, 中文" }).click();
  await expect(catalogLink(page)).toHaveText("探索 開放資料 ↗");
  await expect(
    page.getByRole("link", { name: "City Search 首頁" }),
  ).toBeVisible();
  await expect(page.locator('meta[name="description"]')).toHaveAttribute(
    "content",
    /^City Search：/,
  );
});

test("a late access response cannot rename a restored page", async ({
  page,
}) => {
  const processed = await observeLateReply(page, "GET", "/api/access");
  let release = () => {};
  const hold = new Promise<void>((resolve) => {
    release = resolve;
  });
  let first = true;
  await page.route("**/api/access", async (route) => {
    if (!first) return sendAccess(route, { ...privateAccess, site });
    first = false;
    await hold;
    return sendAccess(route, privateAccess);
  });
  try {
    const request = page.waitForRequest("**/api/access");
    await page.goto("/?lang=en");
    await request;
    await page.evaluate(() => {
      window.dispatchEvent(
        new PageTransitionEvent("pageshow", { persisted: true }),
      );
    });
    await expect(page).toHaveTitle("City Search");
    release();
    await processed();
    await expect(page).toHaveTitle("City Search");
    await expect(catalogLink(page)).toHaveText("Explore Open Data ↗");
  } finally {
    release();
  }
});

test("another site without a title keeps the one of the page", async ({
  page,
}) => {
  const { title, ...untitled } = site;
  await serveAccess(page, { ...privateAccess, site: untitled });
  await page.goto("/?lang=en");
  await expect(catalogLink(page)).toHaveText("Explore Open Data ↗");
  await expect(page).toHaveTitle("depositar AI");
  await expect(page.getByText(title!)).toHaveCount(0);
});

test("a Chinese wordmark keeps normal spacing beside the AI accent", async ({
  page,
}) => {
  const title = "研究資料 AI";
  await serveAccess(page, { ...privateAccess, site: { ...site, title } });
  await page.goto("/?lang=zh-TW");
  const brand = page.locator(".home-title");
  await expect(brand).toHaveText(title);
  await expect(brand.locator("#home-name")).toHaveCSS(
    "letter-spacing",
    "normal",
  );
  const tracking = await brand.locator(".brand-accent").evaluate((node) => {
    const style = getComputedStyle(node);
    return parseFloat(style.letterSpacing) / parseFloat(style.fontSize);
  });
  expect(tracking).toBeCloseTo(-0.065, 3);
});

test("the longest title fits on a narrow page", async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 800 });
  for (const title of [
    "The Data Search of the Greenfield Valley",
    "W".repeat(40),
  ]) {
    await serveAccess(page, { ...privateAccess, site: { ...site, title } });
    await page.goto("/?lang=en");
    await expect(page).toHaveTitle(title);
    const wider = await page.evaluate(
      () => document.documentElement.scrollWidth - innerWidth,
    );
    expect(wider).toBe(0);
  }
});

test("the privacy page links to the other site", async ({ page }) => {
  await page.route("**/trace-policy.json", (route) =>
    route.fulfill({
      json: {
        available: true,
        consent_version: "search-trace-v3",
        consent_versions: ["search-trace-v3", "search-trace-v4"],
        retention_days: 3,
        site,
      },
    }),
  );
  await page.goto("/privacy?lang=zh-TW");
  await expect(page).toHaveTitle("資料與隱私 | City Search");
  await expect(catalogLink(page)).toHaveText("探索 開放資料 ↗");
  await expect(catalogLink(page)).toHaveAttribute("href", site.address);
});

for (const timeZone of ["", "Etc/Unknown"]) {
  test(`the clock of the site counts if the browser's is "${timeZone}"`, async ({
    page,
  }) => {
    await page.addInitScript((name) => {
      const { prototype } = Intl.DateTimeFormat;
      const options = prototype.resolvedOptions;
      prototype.resolvedOptions = function () {
        return { ...options.call(this), timeZone: name };
      };
    }, timeZone);
    await serveAccess(page, privateAccess);
    await page.goto("/?lang=en");
    const pending = page.waitForRequest("**/api/turn");
    await submitWithEnter(page, "Water quality last year");
    const sent = (await pending).postDataJSON();
    expect(sent).toMatchObject({ query: "Water quality last year" });
    expect(sent).not.toHaveProperty("timezone");
  });
}
