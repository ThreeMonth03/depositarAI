import type { Page } from "@playwright/test";
import { expect, test } from "@playwright/test";

import { fixture, reply, results, sampleCards } from "./english-fixture";
import { serveBaseline } from "./visual-baseline";

const labels = {
  "zh-TW": {
    query: "河川水質",
    input: "搜尋或追問",
    disclosure: "查看其他 2 筆可能相關的結果",
    load: "載入更多結果",
  },
  en: {
    query: "River water quality",
    input: "Search or ask a follow-up",
    disclosure: "Show 2 more possible matches",
    load: "Load more results",
  },
};
type Locale = keyof typeof labels;

async function showResults(
  page: Page,
  locale: Locale,
  count: number,
  relevant: number | null,
) {
  const cards = sampleCards(count).map((card, index) => ({
    ...card,
    title:
      locale === "en" ? `Water station ${index + 1}` : `水質測站 ${index + 1}`,
    snippet:
      locale === "en" ? "River water quality records." : "河川水質監測紀錄。",
    ...(index >= 8 && {
      condition_status: "unknown" as const,
      condition_parts: { ...card.condition_parts, time: "unknown" as const },
      temporal_coverage: { start: null, end: null, status: "absent" as const },
    }),
  }));
  await fixture(page, (route) =>
    reply(route, results({ cards, relevant_count: relevant })),
  );
  await page.goto(`/?lang=${locale}`);
  const input = page.getByRole("textbox", { name: labels[locale].input });
  await input.fill(labels[locale].query);
  await input.press("Enter");
  const searchResults = page.locator(".results");
  await expect(searchResults.locator(".result-card")).toHaveCount(count);
  return searchResults;
}

for (const { name, count, relevant, visible } of [
  { name: "unknown relevance", count: 10, relevant: null, visible: true },
  { name: "fewer than ten cards", count: 9, relevant: 9, visible: false },
  { name: "no relevant cards", count: 10, relevant: 0, visible: false },
]) {
  test(`load more with ${name}`, async ({ page }) => {
    const searchResults = await showResults(page, "zh-TW", count, relevant);
    if (visible) {
      await expect(
        searchResults.getByRole("button", {
          name: labels["zh-TW"].load,
          exact: true,
        }),
      ).toBeEnabled();
    } else {
      await expect(searchResults.locator(".show-more-results")).toHaveCount(0);
    }
  });
}

const baseline = process.env.DEPOSITAR_VISUAL_BASE_DIST;
for (const locale of ["zh-TW", "en"] as const) {
  for (const [device, viewport] of Object.entries({
    desktop: { width: 1440, height: 900 },
    mobile: { width: 390, height: 844 },
  })) {
    for (const colorScheme of ["light", "dark"] as const) {
      for (const phase of baseline ? ["before", "after"] : ["after"]) {
        test(`load more ${phase}: ${locale} ${device} ${colorScheme}`, async ({
          page,
          baseURL,
        }) => {
          await page.setViewportSize(viewport);
          await page.emulateMedia({ colorScheme, reducedMotion: "reduce" });
          if (phase === "before")
            await serveBaseline(page, baseURL!, baseline!);

          for (const relevant of [8, 10]) {
            const searchResults = await showResults(page, locale, 10, relevant);
            const disclosure = searchResults.getByRole("button", {
              name: labels[locale].disclosure,
              exact: true,
            });
            await expect(disclosure).toHaveAttribute("aria-expanded", "false");

            if (phase === "after") {
              if (relevant === 8) {
                await expect(
                  searchResults.locator(".show-more-results"),
                ).toHaveCount(0);
              } else {
                const load = searchResults.getByRole("button", {
                  name: labels[locale].load,
                  exact: true,
                });
                await expect(load).toBeEnabled();
                await expect(
                  searchResults.locator(".more-results + .show-more-results"),
                ).toHaveText(labels[locale].load);
              }
            }

            await page.evaluate(() =>
              document.fonts.ready.then(() => undefined),
            );
            await disclosure.evaluate((button) =>
              button.scrollIntoView({ block: "center" }),
            );
            await page.screenshot({
              path: `test-results/ui-preview/load-more-${phase}-${locale}-${device}-${colorScheme}-${relevant}-relevant.png`,
              animations: "disabled",
            });
          }
        });
      }
    }
  }
}
