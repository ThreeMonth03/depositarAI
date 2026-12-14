import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";
import type { Page } from "@playwright/test";
import type { SiteNotice } from "../src/api";
import { anonymousAccess } from "./access-fixture";
import { fixture, reply, search } from "./english-fixture";
import { serveBaseline } from "./visual-baseline";

const notice: SiteNotice = {
  start: "2030-01-15T13:00:00Z",
  end: "2030-01-15T14:00:00Z",
  kind: "scheduled",
  text: "<b>系統更新</b> " + "A".repeat(105),
};
const now = new Date("2030-01-15T12:00:00Z");
const englishNotice: SiteNotice = {
  ...notice,
  kind: "degraded",
  end: "2030-01-16T14:00:00Z",
  text: "Dataset previews will be unavailable during maintenance. You can still search and open records from the results page.",
};
const baseline = process.env.DEPOSITAR_VISUAL_BASE_DIST;

test.use({ timezoneId: "Asia/Taipei" });

const viewports = [
  { width: 1280, height: 900 },
  { width: 1440, height: 900 },
  { width: 390, height: 844 },
];

async function loadHome(page: Page) {
  await page.goto("/");
  await expect(page.getByRole("textbox")).toBeEnabled();
  await page.evaluate(async () => {
    await document.fonts.ready;
  });
}

async function homePositions(page: Page) {
  return page
    .locator(
      ".site-header :is(a, button), .home-title, .composer, .examples button",
    )
    .evaluateAll((elements) =>
      elements.map((element) => element.getBoundingClientRect().top),
    );
}

async function capture(page: Page, name: string) {
  await page.screenshot({
    path: `test-results/ui-preview/${name}.png`,
    animations: "disabled",
  });
}

for (const [locale, labels] of Object.entries({
  "zh-TW": {
    banner: "站台公告",
    kind: "預定維護",
    more: "更多",
    less: "收合",
    dismiss: "關閉公告",
    toggle: "English",
    notice,
  },
  en: {
    banner: "Site announcement",
    kind: "Reduced service",
    more: "More",
    less: "Less",
    dismiss: "Dismiss announcement",
    toggle: "Switch to Chinese",
    notice: englishNotice,
  },
})) {
  test.describe(locale, () => {
    test.use({ locale });

    for (const viewport of viewports) {
      for (const colorScheme of ["light", "dark"] as const) {
        const name = `site-notice-${viewport.width}-${colorScheme}-${locale}`;

        test(`${name} keeps the home layout stable`, async ({
          page,
        }, testInfo) => {
          await page.setViewportSize(viewport);
          await page.emulateMedia({ colorScheme });
          await page.clock.setFixedTime(now);
          let showNotice = false;
          await page.route("**/api/access", (route) =>
            route.fulfill({
              json: {
                ...anonymousAccess,
                site_notice: showNotice ? labels.notice : undefined,
              },
            }),
          );
          const banner = page.getByRole("complementary", {
            name: labels.banner,
          });
          const composer = page.locator(".composer");
          await loadHome(page);
          await expect(page.locator("html")).toHaveAttribute("lang", locale);
          await expect(banner).toHaveCount(0);
          const withoutNotice = await homePositions(page);
          const withoutNoticeTop = (await composer.boundingBox())!.y;

          showNotice = true;
          await loadHome(page);
          const status = banner.getByRole("status");
          await expect(status).toContainText(labels.kind);
          await expect(status).toContainText(labels.notice.text);
          await expect(banner.locator("b")).toHaveCount(0);
          await expect(status).toContainText(/21:00.*22:00/);
          await expect(banner).toHaveCSS(
            "border-left-color",
            colorScheme === "light" ? "rgb(20, 100, 72)" : "rgb(160, 223, 191)",
          );
          await expect(composer).toBeInViewport({ ratio: 1 });
          const withNotice = await homePositions(page);
          const withNoticeTop = (await composer.boundingBox())!.y;
          await testInfo.attach("search-box-top", {
            body: JSON.stringify({
              viewport,
              locale,
              colorScheme,
              withoutNoticeTop,
              withNoticeTop,
            }),
            contentType: "application/json",
          });
          expect(withNotice.length).toBe(withoutNotice.length);
          for (const [index, top] of withNotice.entries())
            expect(Math.abs(top - withoutNotice[index])).toBeLessThanOrEqual(3);
          expect(
            Math.abs(withNoticeTop - withoutNoticeTop),
          ).toBeLessThanOrEqual(3);
          const box = (await banner.boundingBox())!;
          const header = (await page.getByRole("banner").boundingBox())!;
          expect(box.y).toBeGreaterThanOrEqual(header.y + header.height);
          expect(box.y + box.height).toBeLessThan(
            (await page.locator(".home-title").boundingBox())!.y,
          );
          expect(
            await page.evaluate(() => document.documentElement.scrollWidth),
          ).toBe(viewport.width);
          expect((await new AxeBuilder({ page }).analyze()).violations).toEqual(
            [],
          );
          await capture(page, `after-${name}`);

          if (viewport.width === 390) {
            expect(withNoticeTop).toBeLessThan(viewport.height / 2);
            const more = banner.getByRole("button", {
              name: labels.more,
              exact: true,
            });
            await expect(more).toHaveAttribute("aria-expanded", "false");
            const textId = await more.getAttribute("aria-controls");
            const text = banner.locator(`[id="${textId}"]`);
            const clipped = () =>
              text.evaluate((node) => node.scrollHeight > node.clientHeight);
            expect(await clipped()).toBe(true);
            await page
              .getByRole("button", { name: labels.toggle, exact: true })
              .focus();
            await page.keyboard.press("Tab");
            await expect(more).toBeFocused();
            await page.keyboard.press("Enter");
            const less = banner.getByRole("button", {
              name: labels.less,
              exact: true,
            });
            await expect(less).toBeFocused();
            await expect(less).toHaveAttribute("aria-expanded", "true");
            expect(await clipped()).toBe(false);
            await page.keyboard.press("Enter");
            await expect(more).toBeFocused();
            expect(await clipped()).toBe(true);
            await page.keyboard.press("Tab");
            await expect(
              banner.getByRole("button", { name: labels.dismiss }),
            ).toBeFocused();
            await page.keyboard.press("Tab");
            await expect(page.locator(".home-title a")).toBeFocused();
            await page.keyboard.press("Tab");
            await expect(page.getByRole("textbox")).toBeFocused();
          }
        });

        if (baseline) {
          test(`${name} before comparison`, async ({ page, baseURL }) => {
            await page.setViewportSize(viewport);
            await page.emulateMedia({ colorScheme });
            await page.clock.setFixedTime(now);
            await serveBaseline(page, baseURL!, baseline);
            await page.route("**/api/access", (route) =>
              route.fulfill({
                json: { ...anonymousAccess, site_notice: labels.notice },
              }),
            );
            await loadHome(page);
            await expect(
              page.getByRole("complementary", { name: labels.banner }),
            ).toContainText(labels.notice.text);
            await capture(page, `before-${name}`);
          });
        }
      }
    }
  });
}

test.describe("results with a notice", () => {
  test.use({ locale: "en" });

  test("keep the notice between the header and the results", async ({
    page,
  }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await page.emulateMedia({ colorScheme: "dark" });
    await page.clock.setFixedTime(now);
    await fixture(page, (route) => reply(route));
    await page.route("**/api/access", (route) =>
      route.fulfill({
        json: { ...anonymousAccess, site_notice: englishNotice },
      }),
    );
    await loadHome(page);
    await search(page);
    const notice = page.getByRole("complementary", {
      name: "Site announcement",
    });
    const results = page.locator(".results");
    await expect(results).toBeVisible();
    const header = (await page.getByRole("banner").boundingBox())!;
    const box = (await notice.boundingBox())!;
    expect(box.y).toBeGreaterThanOrEqual(header.y + header.height);
    expect(box.y + box.height).toBeLessThan((await results.boundingBox())!.y);
    await page.evaluate(() => window.scrollTo(0, 0));
    await expect(notice).toBeInViewport({ ratio: 1 });
    expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
    await capture(page, "after-site-notice-390-dark-en-results");
  });
});

test("dismissal survives reload only in the same tab and for the same notice", async ({
  page,
  context,
}) => {
  const future = {
    ...notice,
    start: "2099-01-15T13:00:00Z",
    end: "2099-01-15T14:00:00Z",
  };
  let current = future;
  await context.route("**/api/access", (route) =>
    route.fulfill({ json: { ...anonymousAccess, site_notice: current } }),
  );
  await page.goto("/");
  const banner = page.getByRole("complementary", { name: "站台公告" });
  await banner.getByRole("button", { name: "關閉公告" }).click();
  await expect(banner).toHaveCount(0);
  const input = page.getByRole("textbox", { name: "搜尋或追問" });
  await expect(input).toBeFocused();
  await page.reload();
  await expect(input).toBeEnabled();
  await expect(banner).toHaveCount(0);

  const other = await context.newPage();
  await other.goto("/");
  await expect(
    other.getByRole("complementary", { name: "站台公告" }),
  ).toBeVisible();
  await other.close();

  current = { ...future, kind: "degraded" };
  await page.reload();
  await expect(banner).toContainText("服務降級");
});

test("expiry removes the banner from an open search page", async ({ page }) => {
  await page.clock.install({ time: now });
  await page.route("**/api/access", (route) =>
    route.fulfill({ json: { ...anonymousAccess, site_notice: notice } }),
  );
  await page.goto("/");
  const banner = page.getByRole("complementary", { name: "站台公告" });
  await expect(banner).toBeVisible();
  await page.clock.fastForward(2 * 60 * 60 * 1000);
  await expect(banner).toHaveCount(0);
  await expect(page.getByRole("textbox", { name: "搜尋或追問" })).toBeEnabled();
});
