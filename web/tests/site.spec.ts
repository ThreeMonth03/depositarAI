import type { Page } from "@playwright/test";
import { expect, test } from "@playwright/test";

import type { PublicSite } from "../src/generated/public-types";
import english from "../src/locale-en";
import chinese from "../src/locale-zh-tw";
import { privateAccess } from "./access-fixture";
import { fixture, reply, results, sampleCards } from "./english-fixture";

const site: PublicSite = {
  address: "https://open.example.org/data",
  name: { zh: "開放資料", en: "Open Data" },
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
