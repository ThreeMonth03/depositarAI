import AxeBuilder from "@axe-core/playwright";
import { expect, type Locator, type Page, test } from "@playwright/test";

import { expectEnglish, switchToChinese } from "./english-fixture";

test("Search, Help and Privacy share the selected language", async ({
  page,
}) => {
  await page.goto("/help");
  await page
    .getByRole("contentinfo")
    .getByRole("link", { name: "資料與隱私", exact: true })
    .click();
  await expect(page).toHaveURL("/privacy");
  await expect(page.getByRole("heading", { level: 1 })).toHaveText(
    "資料與隱私",
  );
  await page
    .getByRole("button", { name: "English", exact: true })
    .press("Enter");
  await expect(page.getByRole("heading", { level: 1 })).toHaveText(
    "Data and privacy",
  );
  await page.reload();
  await expect(page.locator("html")).toHaveAttribute("lang", "en");
  await page.getByRole("link", { name: "Back to search" }).click();
  await expect(page).toHaveURL("/");
  await expect(page.locator("html")).toHaveAttribute("lang", "en");
});

test("the direct privacy language link honors later explicit choices", async ({
  page,
}) => {
  await page.goto("/privacy?lang=en");
  await expect(page.locator("html")).toHaveAttribute("lang", "en");
  await page
    .getByRole("button", { name: switchToChinese, exact: true })
    .press("Enter");
  await expect(page).toHaveURL("/privacy?lang=zh-TW");
  await page.reload();
  await expect(page.getByRole("heading", { level: 1 })).toHaveText(
    "資料與隱私",
  );
});

const sizes = {
  desktop: { width: 1440, height: 900 },
  mobile: { width: 390, height: 844 },
};
const languages = {
  "zh-TW": {
    path: "/privacy",
    help: "使用說明",
    back: "返回搜尋",
    language: "English",
    title: "資料與隱私",
    source: "原始碼",
  },
  en: {
    path: "/privacy?lang=en",
    help: "Help",
    back: "Back to search",
    language: switchToChinese,
    title: "Data and privacy",
    source: "Source code",
  },
};

/** The home page shows its name below, not in the header. */
async function linkBeforeActions(page: Page, path: string, locale: string) {
  const home = page.getByRole("banner").locator(".brand-mark");
  if (path === "/") {
    await expect(home).toHaveCount(0);
    return page.locator(".skip-search");
  }
  await expect(home).toHaveAttribute("href", `/?lang=${locale}`);
  return home;
}

/** They stand on one line, look the same and follow each other by Tab. */
async function checkHeaderLinks(
  page: Page,
  links: Locator,
  position: { y: number; height: number },
) {
  for (const link of await links.all()) {
    const box = (await link.boundingBox())!;
    expect(
      Math.abs(box.y + box.height / 2 - position.y - position.height / 2),
    ).toBeLessThanOrEqual(1);
    expect(box.height).toBe(44);
    await expect(link).toHaveCSS("border-width", "1px");
    await expect(link).toHaveCSS("text-decoration-line", "none");
    const background = await link.evaluate(
      (node) => getComputedStyle(node).backgroundColor,
    );
    await expect(link).toBeFocused();
    await expect(link).toHaveCSS("outline-style", "solid");
    await expect(link).toHaveCSS("outline-width", "2px");
    await link.hover();
    await expect(link).not.toHaveCSS("background-color", background);
    await page.keyboard.press("Tab");
  }
}

for (const [device, viewport] of Object.entries(sizes)) {
  for (const [locale, copy] of Object.entries(languages)) {
    test(`header, footer and privacy name on ${device} in ${locale}`, async ({
      page,
    }) => {
      await page.setViewportSize(viewport);
      await page.emulateMedia({
        colorScheme: "light",
        reducedMotion: "reduce",
      });
      const capture = async (view: string) => {
        await page.evaluate(() => document.fonts.ready);
        await page.screenshot({
          path: `test-results/ui-preview/header-privacy-${device}-${locale}-${view}.png`,
          animations: "disabled",
        });
      };
      const title = page.getByRole("heading", { level: 1 });
      const header = page.getByRole("banner");
      const trigger = header.locator(".trace-choice > summary");
      const language = header.getByRole("button", {
        name: copy.language,
        exact: true,
      });
      let searchPosition: { x: number; y: number } | undefined;
      // The help stands once: in the header of the search page, and in the
      // footer of the others.
      for (const [path, total] of [
        ["/", 3],
        ["/help", 4],
        ["/privacy", 4],
      ] as const) {
        await page.goto(`${path}?lang=${locale}`);
        if (path === "/") {
          await expect(trigger).toBeVisible();
          await capture("search-closed");
        } else if (path === "/help") {
          await expect(title).toBeFocused();
          await capture("help-top");
        } else {
          await expect(title).toHaveText(copy.title);
          await expect(page).toHaveTitle(`${copy.title} | depositar AI`);
          await capture("privacy-top");
        }
        const footer = page.getByRole("contentinfo");
        const help = page.getByRole("link", { name: copy.help, exact: true });
        await expect(help).toHaveCount(1);
        await expect(help).toHaveAttribute("href", `/help?lang=${locale}`);
        await expect(footer.getByRole("link")).toHaveCount(total);
        await expect(
          footer.getByRole("link", { name: copy.title, exact: true }),
        ).toHaveAttribute("href", `/privacy?lang=${locale}`);
        // The website server knows which version runs, and leads there.
        await expect(
          footer.getByRole("link", { name: copy.source, exact: true }),
        ).toHaveAttribute("href", "/source");
        const external = footer.getByRole("link").last();
        await expect(external).toHaveAttribute(
          "href",
          "https://data.depositar.io",
        );
        await expect(external).toHaveAttribute("target", "_blank");
        await expect(external).toHaveAttribute("rel", "noopener noreferrer");
        const before = await linkBeforeActions(page, path, locale);
        await expect(
          page.getByRole("button", { name: copy.language, exact: true }),
        ).toHaveCount(1);
        const actions = header.locator(".header-actions > :not(.sr-only)");
        await expect(actions.last()).toHaveAccessibleName(copy.language);
        if (path !== "/") {
          await expect(
            header.getByRole("link", { name: copy.back }),
          ).toHaveAttribute("href", `/?lang=${locale}`);
        }
        const links = header.locator(
          ".header-actions > :is(a, button), .header-actions > details > summary",
        );
        await expect(links).toHaveCount(path === "/" ? 3 : 2);
        await before.press("Tab");
        const position = (await language.boundingBox())!;
        searchPosition ??= position;
        expect(Math.abs(position.x - searchPosition.x)).toBeLessThanOrEqual(2);
        expect(Math.abs(position.y - searchPosition.y)).toBeLessThanOrEqual(2);
        await checkHeaderLinks(page, links, position);

        if (path === "/") {
          await trigger.press("Enter");
          await expect(page.locator(".header-panel")).toBeVisible();
          await capture("search-open");
        } else if (path === "/help") {
          await page.goto(`/help?lang=${locale}#limits`);
          await expect(page.locator("h2#limits")).toBeVisible();
          await capture("help-limits");
        } else {
          await page.evaluate(() =>
            window.scrollTo(0, document.documentElement.scrollHeight),
          );
          await capture("footer");
        }
      }
    });

    test(`the test-record link names and opens its destination on ${device} in ${locale}`, async ({
      page,
    }) => {
      await page.setViewportSize(viewport);
      await page.goto(`/?lang=${locale}`);
      await page.locator(".trace-choice > summary").click();
      const details = page.locator(".header-panel").getByRole("link", {
        name: locale === "en" ? "See Data and privacy" : "詳見資料與隱私",
        exact: true,
      });
      await details.click();
      await expect(page).toHaveURL(`/privacy?lang=${locale}#test-records`);
      await expect(page.locator("h2#test-records")).toBeFocused();
      await expect(
        page.locator('.page-tabs [aria-current="location"]'),
      ).toHaveText(locale === "en" ? "Help improve search" : "協助改進搜尋");
      expect(await page.evaluate(() => window.scrollY)).toBe(0);
    });

    test(`every part of the privacy page is readable on ${device} in ${locale}`, async ({
      page,
      baseURL,
    }) => {
      await page.setViewportSize(viewport);
      const offOrigin: string[] = [];
      const apiRequests: string[] = [];
      const origin = new URL(baseURL!).origin;
      await page.route("**/*", (route) => {
        const url = new URL(route.request().url());
        if (url.origin !== origin) {
          offOrigin.push(url.origin);
          return route.abort();
        }
        if (url.pathname.startsWith("/api/")) apiRequests.push(url.pathname);
        return route.continue();
      });
      const response = await page.goto(copy.path);
      expect(response?.status()).toBe(200);
      await expect(page.locator("html")).toHaveAttribute("lang", locale);
      await expect(page.getByRole("heading", { level: 1 })).toHaveText(
        copy.title,
      );
      for (const tab of await page.locator(".page-tabs a").all()) {
        await tab.click();
        const group = new URL(page.url()).hash.slice(1);
        // Nothing on the page has to be opened first.
        await expect(page.locator(".page-card details")).toHaveCount(0);
        expect(
          await page.evaluate(() => document.documentElement.scrollWidth),
        ).toBe(viewport.width);
        const { violations } = await new AxeBuilder({ page }).analyze();
        expect(violations.map(({ id }) => id)).toEqual([]);
        if (locale === "en") await expectEnglish(page, "Data and privacy");
        await page.screenshot({
          path: `test-results/ui-preview/privacy-${group}-${device}-${locale}.png`,
          fullPage: true,
        });
      }
      expect(offOrigin).toEqual([]);
      expect(apiRequests).toEqual([]);
    });
  }
}

for (const locale of ["en", "zh-TW"] as const) {
  const en = locale === "en";
  test(`the sheet has a heading and its close button returns focus to the trigger in ${locale}`, async ({
    page,
  }) => {
    await page.setViewportSize({ ...sizes.mobile, width: 640 });
    await page.goto(`/?lang=${locale}`);
    const trigger = page.locator(".trace-choice > summary");
    const panel = page.locator(".header-panel");
    const name = en ? "Help improve search" : "協助改進搜尋";
    const heading = panel.getByRole("heading", { name, exact: true });
    const close = panel.getByRole("button", {
      name: en ? "Close" : "關閉",
      exact: true,
    });
    await trigger.press("Enter");
    await expect(heading).toBeVisible();
    await expect(panel).toHaveAccessibleName(name);
    await expect(close).toBeVisible();
    const size = (await close.boundingBox())!;
    expect(size.width).toBeGreaterThanOrEqual(44);
    expect(size.height).toBeGreaterThanOrEqual(44);
    await close.click();
    await expect(panel).toBeHidden();
    await expect(trigger).toBeFocused();

    await page.setViewportSize({ ...sizes.mobile, width: 641 });
    await trigger.press("Enter");
    await expect(panel).toBeVisible();
    await expect(heading).toHaveCount(0);
    await expect(close).toHaveCount(0);
  });
}
