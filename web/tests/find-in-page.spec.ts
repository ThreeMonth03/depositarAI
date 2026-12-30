import { expect, test } from "@playwright/test";

import site from "../src/generated/site";
import { searchEnded } from "./ask";
import {
  fixture,
  reply,
  results,
  sampleCards,
  search,
} from "./english-fixture";

test("a match opens the cards and allows refolding", async ({ page }) => {
  const cards = sampleCards(5);
  cards[2].url = site.address + "/dataset/water-2";
  await fixture(page, (route) => reply(route, results({ cards })));
  await page.goto("/?lang=en");
  await search(page);
  const list = page.locator(".results");
  const toggle = list.locator(".more-results-toggle");
  const group = list.locator(".more-results > div");
  const visible = list.locator(".result-card:visible");
  const count = await list.locator(".result-total").textContent();
  await expect(toggle).toHaveAccessibleName("Show more");
  await expect(group).toHaveAttribute("hidden", "until-found");
  await expect(group).toHaveCSS("content-visibility", "hidden");
  await expect(visible).toHaveCount(2);
  const link = group.locator(".card-title a").first();
  await expect(link).toBeHidden();
  await toggle.focus();
  await group.locator(".result-card").first().dispatchEvent("beforematch", {
    bubbles: true,
  });
  await expect(toggle).toHaveAttribute("aria-expanded", "false");

  // The browser itself removes hidden after the event.
  const state = await group.evaluate((element) => {
    element.dispatchEvent(new Event("beforematch"));
    return element.getAttribute("hidden");
  });
  expect(state).toBe("until-found");
  await expect(toggle).toHaveAttribute("aria-expanded", "true");
  await expect(group).not.toHaveAttribute("hidden");
  await expect(toggle).toBeFocused();
  await expect(visible).toHaveCount(5);
  expect(await list.locator(".result-total").textContent()).toBe(count);
  await page.keyboard.press("Tab");
  await expect(link).toBeFocused();
  await toggle.press("Space");
  await expect(group).toHaveAttribute("hidden", "until-found");
  await expect(visible).toHaveCount(2);

  // On paper, a sentence stands in place of the button.
  const folded = list.getByText("3 more results are not printed.");
  await expect(folded).toBeHidden();
  await page.emulateMedia({ media: "print" });
  await expect(folded).toBeVisible();
  await expect(toggle).toBeHidden();
  await page.emulateMedia({ media: "screen" });

  await group.dispatchEvent("beforematch");
  await expect(toggle).toHaveAttribute("aria-expanded", "true");
  await page.emulateMedia({ media: "print" });
  await expect(visible).toHaveCount(5);
  await expect(folded).toHaveCount(0);
  await expect(toggle).toBeHidden();
});

test("an unconfirmed year match keeps the confirmed count", async ({
  page,
}) => {
  const cards = sampleCards(3);
  for (const card of cards.slice(1)) {
    card.temporal_coverage = { start: null, end: null, status: "absent" };
    card.condition_status = "unknown";
    card.condition_parts.time = "unknown";
  }
  const answer = results({
    cards,
    relevant_count: 3,
    applied_conditions: {
      time: {
        start: "2024-01-01",
        end: "2024-12-31",
        field: "data_coverage",
        relation: "overlaps",
        endpoints: "inclusive",
      },
      formats: null,
      place: null,
    },
    condition_counts: { match: 1, unknown: 2, outside: 0, not_checked: 0 },
  });
  await fixture(page, (route) => reply(route, answer));
  await page.goto("/?lang=en");
  await search(page);
  const toggle = page.locator(".more-results-toggle");
  await expect(toggle).toHaveAccessibleName("Show more");
  await expect(page.locator(".result-card:visible")).toHaveCount(1);
  await page.locator(".more-results > div").dispatchEvent("beforematch");
  await expect(toggle).toHaveAttribute("aria-expanded", "true");
  await expect(page.locator(".result-card:visible")).toHaveCount(3);
  await expect(page.locator(".result-count")).toHaveText("1");
});

test("a text link reveals a file inside a folded duplicate", async ({
  page,
}) => {
  const cards = sampleCards(5);
  const duplicate_key = "a".repeat(64);
  cards[2].coverage_counties = ["63000"];
  cards[2].presentation = { duplicate_key };
  cards[4].presentation = {
    duplicate_key,
    missing_links: ["reservoir-readings.csv"],
  };
  await fixture(page, (route) => reply(route, results({ cards })));
  await page.goto("/?lang=en");
  await search(page);
  const list = page.locator(".results");
  const file = list.getByText("reservoir-readings.csv", { exact: true });
  await expect(file).toHaveCount(1);
  await expect(file).toBeHidden();
  await expect(list.locator(".more-results > div")).toHaveAttribute(
    "hidden",
    "until-found",
  );
  // A hyphen has a meaning of its own in a text fragment.
  await page.evaluate(() => {
    location.hash = "#:~:text=reservoir%2Dreadings.csv";
  });
  await expect(file).toBeInViewport();
  await expect(list.locator(".more-results-toggle")).toHaveAttribute(
    "aria-expanded",
    "true",
  );
  await expect(list.locator(".card-rank:visible")).toHaveText([
    "1.",
    "2.",
    "3.",
    "5.",
    "4.",
  ]);
  await expect(list.locator(".map-viewport, img")).toHaveCount(0);
});

test("a file match opens an earlier list and restores its navigation", async ({
  page,
}) => {
  const cards = sampleCards(5);
  cards[3].presentation = { missing_links: ["historical-samples.csv"] };
  await fixture(page, (route) => {
    const { version } = route.request().postDataJSON();
    return reply(route, version ? results() : results({ cards }));
  });
  await page.goto("/?lang=en");
  await search(page);
  await searchEnded(page, 1);
  await search(page, "Birds");
  await searchEnded(page, 2);
  const earlier = page.locator("details.previous-results");
  const file = earlier.getByText("historical-samples.csv");
  await expect(file).toHaveCount(1);
  await expect(earlier).not.toHaveAttribute("open");
  await page.evaluate(() => {
    location.hash = "#:~:text=historical%2Dsamples.csv";
  });
  await expect(file).toBeInViewport();
  await expect(earlier).toHaveAttribute("open", "");
  await expect(earlier.locator(".more-results-toggle")).toHaveAttribute(
    "aria-expanded",
    "true",
  );
  await expect(
    page.getByRole("button", { name: "View next results" }),
  ).toBeVisible();
  await expect(
    page.locator(".results").last().locator(".more-results-toggle"),
  ).toHaveAttribute("aria-expanded", "false");
});

test("a match opens only the cards already returned", async ({ page }) => {
  const turns: string[] = [];
  page.on("request", (request) => {
    if (request.url().endsWith("/api/turn")) turns.push(request.url());
  });
  const answer = results({
    cards: sampleCards(10),
    relevant_count: 8,
    more_relevant: true,
  });
  await fixture(page, (route) => reply(route, answer));
  await page.goto("/?lang=en");
  await search(page);
  const list = page.locator(".results");
  const load = list.getByRole("button", { name: "Show more results" });
  await expect(list.locator(".result-card:visible")).toHaveCount(8);
  await expect(load).toHaveCount(0);
  await list.locator(".more-results > div").dispatchEvent("beforematch");
  await expect(list.locator(".result-card:visible")).toHaveCount(10);
  await expect(load).toBeVisible();
  expect(turns).toHaveLength(1);
});
