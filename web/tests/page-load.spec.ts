import type { Page } from "@playwright/test";
import { expect as baseExpect, test } from "@playwright/test";

import site from "../src/generated/site";
import {
  activeAlert,
  newSession,
  pauseClock,
  privateAccess,
  submitRivers,
} from "./access-fixture";

// A page that loads again by itself takes a few seconds longer.
const expect = baseExpect.configure({ timeout: 10_000 });
const program = "**/assets/index-*.js";
const styles = "**/assets/index-*.css";
const notices = {
  "zh-TW": {
    text: "頁面沒有完整載入，可能是同時連線的人太多。",
    button: "重新載入",
    catalog: "前往原始的資料集目錄",
    needsScript: "這個網站需要 JavaScript，請在瀏覽器開啟後重新載入。",
  },
  en: {
    text: "The page didn't load completely. There may be too many visitors right now.",
    button: "Reload",
    catalog: "Go to the original catalog",
    needsScript:
      "This site needs JavaScript. Turn it on in your browser, then reload the page.",
  },
};
const locales = ["zh-TW", "en"] as const;
// The page waits up to three seconds before it loads again.
const latestReloadMs = 3500;

/** Refuse a file the first times, as a limit does, and count the page loads. */
async function refuse(page: Page, file: string | RegExp, times: number) {
  const seen = { loads: 0, refused: 0 };
  page.on("request", (request) => {
    if (request.isNavigationRequest()) seen.loads++;
  });
  await page.route(file, (route) =>
    seen.refused < times
      ? (seen.refused++, route.fulfill({ status: 429 }))
      : route.continue(),
  );
  return seen;
}

test.beforeEach(({ page }) =>
  page.route("**/api/access", (route) =>
    route.fulfill({ json: privateAccess }),
  ),
);

for (const [path, file] of [
  ["/", program],
  ["/", styles],
  // This part loads after the program has started.
  ["/privacy", /\/assets\/page-(?!start)/],
] as const)
  test(`${path} loads again without ${file}`, async ({ page }) => {
    const seen = await refuse(page, file, 1);
    await page.goto(path);
    await expect.poll(() => seen).toEqual({ loads: 2, refused: 1 });
    await expect(page.getByRole("main")).toBeVisible();
    await expect(page.locator(".start-notice")).toBeHidden();
  });

test("a page that works does not load again", async ({ page }) => {
  // Without the English texts, the page appears in Chinese.
  await pauseClock(page);
  const seen = await refuse(page, "**/assets/locale-en-*.js", 1);
  await page.goto("/?lang=en");
  await expect(page.locator("html")).toHaveAttribute("lang", "zh-TW");
  await expect(page.getByRole("main")).toBeVisible();
  await expect.poll(() => seen.refused).toBe(1);
  await page.clock.runFor(latestReloadMs);
  expect(seen).toEqual({ loads: 1, refused: 1 });
});

for (const locale of locales)
  test(`the ${locale} page says that a file is missing`, async ({ page }) => {
    const other = notices[locale === "en" ? "zh-TW" : "en"];
    const seen = await refuse(page, program, 2);
    await page.goto(`/?lang=${locale}`);
    const notice = activeAlert(page);
    await expect(notice).toContainText(notices[locale].text, {
      useInnerText: true,
    });
    await expect(notice.getByText(other.text)).toBeHidden();
    // The page tried again by itself once, and then leaves it to the visitor.
    expect(seen).toEqual({ loads: 2, refused: 2 });
    await notice.getByRole("link", { name: notices[locale].button }).click();
    await expect(page.getByRole("main")).toBeVisible();
    await expect(page).toHaveURL(`/?lang=${locale}`);
  });

test("the page does not reload itself without storage", async ({ page }) => {
  await pauseClock(page);
  await page.addInitScript(() => {
    Storage.prototype.setItem = () => {
      throw new DOMException("blocked", "SecurityError");
    };
  });
  const seen = await refuse(page, program, Infinity);
  await page.goto("/");
  await expect(activeAlert(page)).toBeVisible();
  await page.clock.runFor(latestReloadMs);
  expect(seen).toEqual({ loads: 1, refused: 1 });
});

for (const running of [false, true])
  test(`missing styles keep a ${running ? "running search" : "draft"}`, async ({
    page,
  }) => {
    await pauseClock(page);
    const seen = await refuse(page, styles, 1);
    await page.route("**/api/session", (route) =>
      route.fulfill({ json: newSession }),
    );
    await page.route("**/api/turn", () => {});
    await page.goto("/");
    const input = page.getByRole("search").getByRole("textbox");
    // Recovery records the attempt before scheduling the reload.
    await expect
      .poll(() =>
        page.evaluate(() => sessionStorage.getItem("depositar.page-reload")),
      )
      .not.toBeNull();
    if (running) {
      const sent = page.waitForRequest("**/api/turn");
      await submitRivers(page);
      await sent;
      await expect(page.locator(".search-progress")).toBeVisible();
    } else await input.fill("河川水質");
    await page.clock.runFor(latestReloadMs);
    const notice = page.locator(".start-notice");
    await expect(notice.getByRole("link", { name: "重新載入" })).toBeVisible();
    expect(seen).toEqual({ loads: 1, refused: 1 });
    if (running) await expect(page.locator(".search-progress")).toBeVisible();
    else await expect(input).toHaveValue("河川水質");
  });

test("the notice appears below a page without its style", async ({ page }) => {
  await refuse(page, styles, Infinity);
  await page.goto("/");
  await expect(activeAlert(page)).toBeVisible();
  await expect(page.getByRole("main")).toBeVisible();
});

async function expectBilingualNotice(page: Page) {
  const notice = page.locator(".start-notice");
  await expect(notice).toBeHidden();
  // Skip the wait of the style sheet that belongs to the notice.
  await page.evaluate(() =>
    document.getAnimations().forEach((animation) => animation.finish()),
  );
  for (const locale of locales) {
    await expect(notice.getByText(notices[locale].text)).toBeVisible();
    const link = notice.getByRole("link", { name: notices[locale].catalog });
    await expect(link).toBeVisible();
    await expect(link).toHaveAttribute("href", site.address);
  }
}

test("the notice appears if no file arrives at all", async ({ page }) => {
  await refuse(page, "**/assets/**", Infinity);
  await page.goto("/");
  await expectBilingualNotice(page);
});

test("the notice is in the page while recovery is still loading", async ({
  page,
}) => {
  const recovery = "**/assets/startup-recovery-*.js";
  await page.route(recovery, () => {});
  const requested = page.waitForRequest(recovery);
  await page.goto("/", { waitUntil: "commit" });
  await requested;
  await expectBilingualNotice(page);
  await expect(page.locator("#root")).toBeEmpty();
});

// nginx puts this line into the page if the site offers its catalog as a file.
const catalogLine =
  '<p class="catalog-download"><a href="/catalog">Download the catalog</a></p>';
const withCatalogLine = (page: Page) =>
  page.route("/", async (route) => {
    const response = await route.fetch();
    const html = await response.text();
    expect(html).toContain("<!-- catalog-link -->");
    await route.fulfill({
      response,
      body: html.replace("<!-- catalog-link -->", catalogLine),
    });
  });

test("the line for readers without JavaScript stays out of the page", async ({
  page,
}) => {
  await withCatalogLine(page);
  await page.goto("/");
  await expect(page.locator(".site-footer")).toBeVisible();
  await expect(page.locator(".catalog-download")).toHaveCount(1);
  await expect(page.locator(".catalog-download")).toBeHidden();
});

test.describe("without JavaScript", () => {
  test.use({ javaScriptEnabled: false });
  test("the page says that it needs JavaScript", async ({ page }) => {
    await page.goto("/");
    await expect(page.locator("noscript p")).toHaveText(
      locales.map((locale) => notices[locale].needsScript),
    );
    await expect(page.locator("noscript p").first()).toBeVisible();
    await expect(page.locator(".start-notice")).toBeHidden();
  });

  test("the page leads to the catalog", async ({ page }) => {
    await withCatalogLine(page);
    await page.goto("/");
    await expect(
      page.getByRole("link", { name: "Download the catalog" }),
    ).toBeVisible();
  });
});
