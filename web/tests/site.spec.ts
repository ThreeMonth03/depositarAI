import type { Page } from "@playwright/test";
import { expect, test } from "@playwright/test";

import type { PublicSite } from "../src/generated/public-types";
import english from "../src/locale-en";
import chinese from "../src/locale-zh-tw";
import { privateAccess } from "./access-fixture";
import {
  fixture,
  reply,
  response,
  results,
  sampleCards,
} from "./english-fixture";

const site: PublicSite = {
  address: "https://open.example.org/data",
  name: { zh: "開放資料", en: "Open Data" },
  examples: [],
};
const buses = {
  label: { zh: "公車路線", en: "Bus routes" },
  query: { zh: "找公車路線資料", en: "Find data about bus routes" },
};
const catalogLink = (page: Page) => page.locator(".site-footer .explore");

test("no text names our site where another one belongs", () => {
  for (const [texts, name] of [
    [english, site.name.en],
    [chinese, site.name.zh],
  ] as const) {
    const other = JSON.stringify(texts(name));
    expect(other).toContain(name);
    expect(other).not.toMatch(/depositar(?! AI)/);
  }
});

test("the page names our site before the website answers", async ({ page }) => {
  let answer = () => {};
  const answered = new Promise<void>((resolve) => (answer = resolve));
  await page.route("**/api/access", async (route) => {
    await answered;
    await route.fulfill({ json: privateAccess });
  });
  await page.goto("/?lang=en");
  for (const step of [answer, () => {}]) {
    await expect(page.locator(".home-subtitle")).toHaveText(
      "Find research data on depositar.",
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
  await page.route("**/api/access", (route) =>
    route.fulfill({ json: { ...privateAccess, site } }),
  );
  await page.goto("/?lang=en");
  await expect(page.locator(".home-subtitle")).toHaveText(
    "Find research data on Open Data.",
  );
  await expect(catalogLink(page)).toHaveText("Explore Open Data ↗");
  await expect(catalogLink(page)).toHaveAttribute("href", site.address);

  await page.getByRole("textbox").fill("bridges");
  await page.getByRole("textbox").press("Enter");
  const shown = page.locator(".result-card");
  await expect(shown).toHaveCount(2);
  await expect(
    shown.first().getByRole("link", { name: "Bridges" }),
  ).toHaveAttribute("href", cards[0].url);
  await expect(shown.first()).toContainText("Open Data");
  await expect(shown.last()).toContainText("Rivers");
  await expect(shown.last().getByRole("link", { name: "Rivers" })).toHaveCount(
    0,
  );

  await page.getByRole("button", { name: "Switch to Chinese, 中文" }).click();
  await expect(catalogLink(page)).toHaveText("探索 開放資料 ↗");
});

for (const [language, key] of [
  ["zh-TW", "zh"],
  ["en", "en"],
] as const)
  test(`another site shows its own examples in ${language}`, async ({
    page,
  }) => {
    await page.route("**/api/access", (route) =>
      route.fulfill({
        json: { ...privateAccess, site: { ...site, examples: [buses] } },
      }),
    );
    await page.goto(`/?lang=${language}`);
    const shown = page.locator(".examples button");
    await expect(shown).toHaveCount(1);
    await expect(shown).toContainText(buses.label[key]);
    await shown.click();
    await expect(page.getByRole("textbox")).toHaveValue(buses.query[key]);

    await page.goto(`/help?lang=${language}`);
    const example = page.locator(".page-example");
    await expect(example.locator("strong")).toHaveText(buses.query[key]);
    const opened = page.context().waitForEvent("page");
    await example.getByRole("link").click();
    const search = await opened;
    await expect(search.getByRole("textbox")).toHaveValue(buses.query[key]);
  });

test("a site without examples shows only the search box", async ({ page }) => {
  await fixture(page, (route) =>
    reply(route, {
      ...response("rejected", ""),
      message: { code: "off_topic", params: {} },
    }),
  );
  await page.route("**/api/access", (route) =>
    route.fulfill({ json: { ...privateAccess, site } }),
  );
  await page.goto("/help?lang=en");
  await expect(page.locator("#usage")).toBeVisible();
  await expect(page.locator(".page-example")).toHaveCount(0);

  await page.goto("/?lang=en");
  const box = page.getByRole("textbox");
  await expect(box).toBeEnabled();
  await expect(page.locator(".examples")).toHaveCount(0);
  await box.fill("Suggest a café name");
  await box.press("Enter");
  await page.getByRole("button", { name: "Enter a dataset topic" }).click();
  await expect(box).toBeFocused();
  await expect(box).toHaveValue("");
});

test("the privacy page links to the other site", async ({ page }) => {
  await page.route("**/trace-policy.json", (route) =>
    route.fulfill({
      json: {
        available: true,
        notice_version: "search-trace-v3",
        notice_versions: ["search-trace-v3", "search-trace-v4"],
        retention_days: 3,
        site,
      },
    }),
  );
  await page.goto("/privacy?lang=zh-TW");
  await expect(catalogLink(page)).toHaveText("探索 開放資料 ↗");
  await expect(catalogLink(page)).toHaveAttribute("href", site.address);
});
