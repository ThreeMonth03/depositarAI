import type { Page } from "@playwright/test";
import { expect, test } from "@playwright/test";

import type { CatalogField, SearchConditions } from "../src/api/endpoints";
import { anonymousAccess } from "./access-fixture";
import { searchEnded } from "./ask";
import {
  advance,
  conditions,
  englishScreenshots,
  fixture,
  longPublishers,
  reply,
  response,
  results,
  sampleCards,
  search,
} from "./english-fixture";

test.use({ locale: "en-US", timezoneId: "Asia/Taipei" });

const viewports = {
  desktop: { width: 1440, height: 900 },
  mobile: { width: 390, height: 844 },
};
const schemes = ["light", "dark"] as const;
const banner = (page: Page) => page.getByRole("banner");
const toolbar = (page: Page) =>
  page.getByRole("group", { name: "Edit search filters" });
const latest = (page: Page) => page.locator(".results").last();
const coordinateGroup = (page: Page) =>
  page.getByRole("group", {
    name: "Enter area coordinates (decimal degrees)",
  });
const coordinatePreview = (page: Page) =>
  coordinateGroup(page).getByRole("button", { name: "Preview coordinates" });
const overviewText =
  "The datasets track water quality and publish station observations.";
const longitudeError = /West longitude must be less than east longitude/;

test("the result count clears Download with spaced text at 320px", async ({
  page,
}) => {
  await page.setViewportSize({ width: 320, height: 256 });
  await fixture(page, (route) => reply(route));
  await page.goto("/?lang=en");
  await search(page);
  const count = latest(page).locator(".result-total");
  await expect(count).toContainText("2 strong matches");
  await page.addStyleTag({
    content: `
      * {
        line-height: 1.5 !important;
        letter-spacing: .12em !important;
        word-spacing: .16em !important;
      }
      p { margin-bottom: 2em !important; }
    `,
  });
  const download = latest(page).locator(".result-export > summary");
  await expect(download).toBeVisible();
  const label = (await count.boundingBox())!;
  const menu = (await download.boundingBox())!;
  expect(label.x + label.width).toBeLessThanOrEqual(menu.x);
  expect(
    await count.evaluate((node) => node.scrollWidth <= node.clientWidth),
  ).toBe(true);
});

async function showFilters(page: Page) {
  await expect(toolbar(page)).toBeVisible();
  for (const name of [/^More filters/, /^More$/]) {
    const toggle = toolbar(page).getByRole("button", { name });
    if (
      (await toggle.isVisible()) &&
      (await toggle.getAttribute("aria-expanded")) === "false"
    )
      await toggle.click();
  }
}

async function openFilter(page: Page, name: string) {
  await showFilters(page);
  await toolbar(page).getByRole("button", { name, exact: true }).click();
  const editor = toolbar(page).getByRole("form");
  await expect(editor).toBeVisible();
  return editor;
}

async function mapFixture(page: Page) {
  await fixture(page, (route) => {
    const { edit } = route.request().postDataJSON();
    const place = edit?.value.area ?? "region:北部";
    const cards = sampleCards(3);
    cards[0].condition_parts.place = "match";
    cards[0].coverage_counties = ["63000", "65000", "68000"];
    cards[1].condition_parts.place = "match";
    cards[2].condition_parts.place = "unknown";
    const result = results({
      cards,
      applied_conditions: { ...conditions, place },
    });
    return reply(route, result);
  });
}

async function fillReversedLongitudes(page: Page) {
  for (const [name, value] of Object.entries({
    "West longitude": "122",
    "East longitude": "121",
    "South latitude": "22",
    "North latitude": "25",
  }))
    await coordinateGroup(page).getByLabel(name).fill(value);
}

const maintenance = {
  status: 503,
  headers: { "Retry-After": "Thu, 01 Jan 2099 04:30:00 GMT" },
  json: { error: { code: "public_entry_maintenance" } },
};
const challenge = {
  status: 403,
  json: { error: { code: "challenge_required" } },
};
const facets = {
  data_type: [{ value: "Observations", count: 5 }],
  language: [
    { value: "eng", count: 4 },
    { value: "zho", count: 1 },
  ],
  publisher: [{ value: "River Monitoring Center", count: 5 }],
};

for (const [device, viewport] of Object.entries(viewports)) {
  for (const scheme of schemes) {
    test.describe(`English ${device} ${scheme}`, () => {
      test.use({ viewport, colorScheme: scheme, reducedMotion: "reduce" });

      test("home, header consent, example draft, and Help", async ({
        page,
      }) => {
        const capture = englishScreenshots(page, device, scheme);
        await fixture(page, (route) => reply(route));
        await page.goto("/");
        await expect(advance(page)).toBeEnabled();
        await capture("home");
        const trace = banner(page).locator(".trace-choice > summary");
        await expect(trace).toHaveAccessibleName("Help improve search");
        await trace.press("Enter");
        await expect(
          page.getByRole("checkbox", { name: /I understand and agree/ }),
        ).toBeVisible();
        await capture("header-panel");
        await capture("search-improvement", banner(page));
        await trace.press("Escape");
        const example = page.getByRole("button", {
          name: /Northern Taiwan soil temperature \(CSV\): use this example/,
        });
        await example.press("Enter");
        await expect(advance(page)).toHaveValue(
          "Find soil temperature in northern Taiwan, 2022, CSV only.",
        );
        await capture("example-draft");
        await banner(page)
          .getByRole("link", { name: "Help", exact: true })
          .click();
        await expect(
          page.getByRole("heading", { name: "Help", exact: true }),
        ).toBeVisible();
        await capture("help-pointer");
        await capture("help-header", banner(page));
        await capture("help");
      });

      test("results, details, weaker matches, expansion, and feedback", async ({
        page,
      }) => {
        const capture = englishScreenshots(page, device, scheme);
        let expanded = false;
        await fixture(page, (route) => {
          const { query, edit } = route.request().postDataJSON();
          if (edit?.op === "repeat") expanded = true;
          const cardCount = expanded
            ? 12
            : query === "More river stations"
              ? 10
              : 5;
          const result = results({
            cards: sampleCards(cardCount),
            relevant_count: cardCount === 10 ? 10 : 2,
            facets,
          });
          result.notices = [{ code: "preference_unapplied", params: {} }];
          return reply(route, result);
        });
        await page.goto("/");
        await search(page);
        const first = latest(page).locator(".result-card").first();
        await expect(first).toBeVisible();
        await expect(
          first.getByRole("button", { name: "Report as not relevant" }),
        ).toHaveText("Report as not relevant");
        await expect(
          latest(page).getByRole("region", { name: "AI summary" }),
        ).toContainText("The datasets track");
        await expect(latest(page).locator(".result-total")).toContainText(
          "2 strong matches",
        );
        await expect(latest(page).locator(".result-card:visible")).toHaveCount(
          2,
        );
        await capture("results");
        await capture("results-header", banner(page));
        await capture("candidate-descriptions");
        await capture("description-collapsed");
        await first
          .getByRole("button", { name: /Show full description/ })
          .click();
        await expect(
          first.getByRole("button", { name: /Show less/ }),
        ).toBeVisible();
        await capture("description-expanded");
        await first
          .getByText("The catalog has no links for these files")
          .click();
        await expect(first.getByText("Unnamed file")).toBeVisible();
        await latest(page).getByText("About these results").click();
        await expect(
          latest(page).getByText(
            "Preferences weren’t applied as filters. Check them on the dataset page.",
          ),
        ).toBeVisible();
        await capture("result-details");
        await latest(page)
          .getByRole("button", { name: "Show 3 more possible matches" })
          .click();
        await expect(latest(page).locator(".result-card:visible")).toHaveCount(
          5,
        );
        await capture("weaker-matches");
        const feedback = latest(page).getByRole("group", {
          name: "Were these results helpful?",
        });
        await capture("feedback");
        await feedback
          .getByRole("button", { name: "Yes", exact: true })
          .press("Enter");
        await expect(feedback.getByRole("status")).toHaveText(
          "Thank you for your feedback",
        );
        await capture("feedback-submitted");
        await searchEnded(page);
        await search(page, "More river stations");
        await expect(latest(page).locator(".result-card")).toHaveCount(10);
        const more = page.getByRole("button", {
          name: "Load more results",
          exact: true,
        });
        await expect(more).toBeVisible();
        await capture("show-more");
        await more.click();
        await expect(
          page.getByText("Loaded more results", { exact: true }),
        ).toBeVisible();
        await expect(latest(page).locator(".result-card")).toHaveCount(12);
        await capture("results-expanded");
      });

      test("clarification, off-topic and safety prompts, and follow-up notice", async ({
        page,
      }) => {
        const capture = englishScreenshots(page, device, scheme);
        await fixture(page, (route) => {
          const { query } = route.request().postDataJSON();
          if (query === "Which dataset?")
            return reply(
              route,
              response(
                "clarification_required",
                "Which dataset do you mean? Try adding a name.",
              ),
            );
          if (query === "Suggest a café name")
            return reply(route, {
              ...response("rejected", ""),
              message: { code: "off_topic", params: {} },
              search_anyway: "a".repeat(64),
            });
          if (query === "Restricted example")
            return reply(
              route,
              response(
                "rejected",
                "This request was blocked by the safety check.",
              ),
            );
          return reply(route);
        });
        await page.goto("/");
        await search(page);
        await expect(latest(page)).toBeVisible();
        await searchEnded(page);
        await search(page, "Which dataset?");
        await expect(
          page.getByText("New filters haven’t been applied.", { exact: true }),
        ).toBeVisible();
        await capture("clarification");
        await searchEnded(page);
        await search(page, "Suggest a café name");
        await expect(
          page.getByRole("button", { name: /Search for .+ anyway/ }),
        ).toBeVisible();
        await page
          .getByRole("button", { name: "Edit your question" })
          .press("Enter");
        await expect(advance(page)).toHaveValue("Suggest a café name");
        await capture("search-anyway-off-topic");
        await expect(
          page.getByText("No new filters were applied.", { exact: true }),
        ).toBeVisible();
        await capture("followup-notice");
        await searchEnded(page);
        await search(page, "Restricted example");
        await expect(
          page.getByText("This request was blocked by the safety check."),
        ).toBeVisible();
        await capture("search-anyway-unsafe");
      });

      test("search progress, reconnecting, and maintenance recovery", async ({
        page,
      }) => {
        const capture = englishScreenshots(page, device, scheme);
        const hold = Promise.withResolvers<void>();
        let reconnecting = false;
        await fixture(page, async (route) => {
          const { query } = route.request().postDataJSON();
          if (query === "Find recent observations") await hold.promise;
          if (query === "Simulate connection loss" && !reconnecting) {
            reconnecting = true;
            return route.fulfill({ status: 502 });
          }
          if (query === "Simulate maintenance")
            return route.fulfill(maintenance);
          return reply(route);
        });
        const lookup = Promise.withResolvers<void>();
        await page.route("**/api/session", async (route) => {
          if (route.request().method() !== "GET") return route.fallback();
          await lookup.promise;
          return route.fallback();
        });
        await page.goto("/");
        await search(page);
        await expect(latest(page)).toBeVisible();
        await searchEnded(page);
        try {
          await search(page, "Find recent observations");
          await expect(
            page.getByRole("button", { name: "Stop waiting" }),
          ).toBeVisible();
          await capture("follow-up-wait");
        } finally {
          hold.resolve();
        }
        await expect(page.locator(".message.assistant")).toHaveCount(2);
        await searchEnded(page);
        try {
          await search(page, "Simulate connection loss");
          await expect(page.locator(".turn-announcement")).toHaveText(
            "Connection lost. Reconnecting…",
          );
          await capture("reconnecting");
        } finally {
          lookup.resolve();
        }
        // The site never got this question, so the page offers it again.
        await expect(
          page.getByRole("button", { name: "Try this search again" }),
        ).toBeVisible();
        await searchEnded(page);
        await search(page, "Simulate maintenance");
        await expect(
          page
            .getByRole("alert")
            .filter({ hasText: "Search is down for maintenance" }),
        ).toBeVisible();
        await capture("error");
        await capture("maintenance");
      });

      test("a transient error can recover into keyword-only results", async ({
        page,
      }) => {
        const capture = englishScreenshots(page, device, scheme);
        let attempts = 0;
        await fixture(page, (route) =>
          ++attempts === 1
            ? route.fulfill({
                status: 503,
                json: { error: { code: "upstream_unavailable" } },
              })
            : reply(
                route,
                results({ warnings: ["vector_recall_unavailable"] }),
              ),
        );
        await page.goto("/");
        await search(page);
        const alert = page.locator(".state-notice");
        await expect(alert).toContainText("We couldn’t complete your search.");
        await alert
          .getByRole("button", { name: "Try this search again" })
          .click();
        await expect(
          latest(page).getByText(
            "Only the words you typed were compared. Some results may be missing.",
          ),
        ).toBeVisible();
        await capture("keyword-fallback");
      });

      test("site announcement and browser verification", async ({ page }) => {
        const capture = englishScreenshots(page, device, scheme);
        await page.route("**/api/access", (route) =>
          route.fulfill({
            json: {
              ...anonymousAccess,
              site_notice: {
                kind: "scheduled",
                start: "2099-01-15T13:00:00Z",
                end: "2099-01-15T14:00:00Z",
                text: "Search will be briefly unavailable during maintenance.",
              },
            },
          }),
        );
        await page.goto("/");
        await expect(
          page.getByRole("complementary", { name: "Site announcement" }),
        ).toBeVisible();
        await capture("site-notice");
        await page.addInitScript(() =>
          sessionStorage.setItem(
            "depositar.verification.redirectedAt",
            String(Date.now()),
          ),
        );
        await page.route("**/api/access", (route) => route.fulfill(challenge));
        await page.reload();
        await expect(
          page.getByRole("button", { name: "Verify again" }),
        ).toBeVisible();
        await capture("verification-required");
      });

      test("map disclosure, coordinate errors, and a selected box", async ({
        page,
      }) => {
        const capture = englishScreenshots(page, device, scheme);
        await mapFixture(page);
        await page.goto("/?lang=en");
        await expect(advance(page)).toBeEnabled();
        await expect(
          page.getByRole("button", { name: "Area", exact: true }),
        ).toHaveCount(0);
        await search(page);
        await expect(
          latest(page).getByRole("button", {
            name: "Remove filter: Northern Taiwan",
          }),
        ).toBeVisible();
        await expect(latest(page).getByText(overviewText)).toBeVisible();
        await capture("collapsed-map");
        const card = latest(page).getByRole("article").first();
        await expect(
          card.getByLabel(
            "Area coverage: Taipei City, New Taipei City, Taoyuan City",
          ),
        ).toHaveText("Taipei City, New Taipei City +1 more");
        await capture("area-coverage", card);
        const editor = await openFilter(page, "Area");
        const map = page.getByRole("region", { name: "Search area map" });
        await expect(
          map.getByRole("button", { name: "Zoom in" }),
        ).toBeVisible();
        const coordinates = coordinateGroup(page);
        const preview = coordinatePreview(page);
        await fillReversedLongitudes(page);
        await preview.click();
        await expect(coordinates.getByRole("alert")).toHaveText(longitudeError);
        await capture("coordinate-error");
        await coordinates.getByLabel("West longitude").fill("120");
        await preview.click();
        await expect(page.getByText(/Area selected:/)).toBeVisible();
        await capture("area-panel", editor);
        await editor
          .getByRole("button", { name: "Apply", exact: true })
          .click();
        await expect(
          latest(page).getByRole("button", {
            name: "Edit filter: Map selection",
          }),
        ).toBeVisible();
        await expect(latest(page).getByText(/\d not clear/)).toBeVisible();
        await capture("map-box");
      });

      test("coordinate preview survives a late AI summary", async ({
        page,
      }) => {
        await mapFixture(page);
        const summary = Promise.withResolvers<void>();
        await page.route("**/api/overview", async (route) => {
          await summary.promise;
          await route.fallback();
        });
        const preview = coordinatePreview(page);
        try {
          await page.goto("/?lang=en");
          // Prevent scroll anchoring from masking movement at the pointer.
          await page.addStyleTag({
            content: "html { overflow-anchor: none; }",
          });
          await search(page);
          await expect(toolbar(page)).toBeVisible();
          await openFilter(page, "Area");
          await expect(
            coordinateGroup(page).getByLabel("West longitude"),
          ).not.toHaveValue("");
          await fillReversedLongitudes(page);
          await expect(latest(page).locator(".overview-status")).toBeVisible();
          await preview.scrollIntoViewIfNeeded();
          const { x, y, width, height } = (await preview.boundingBox())!;
          const point = { x: x + width / 2, y: y + height / 2 };
          const previewAtPointer = () =>
            preview.evaluate(
              (button, target) =>
                button.contains(document.elementFromPoint(target.x, target.y)),
              point,
            );
          await page.mouse.move(point.x, point.y);
          expect(await previewAtPointer()).toBe(true);
          await page.mouse.down();
          try {
            summary.resolve();
            await expect(latest(page).getByText(overviewText)).toBeVisible();
            expect(await previewAtPointer()).toBe(true);
          } finally {
            await page.mouse.up();
          }
        } finally {
          summary.resolve();
        }

        const coordinates = coordinateGroup(page);
        const alert = coordinates.getByRole("alert");
        const west = coordinates.getByLabel("West longitude");
        await expect(alert).toHaveText(longitudeError);
        await expect(west).toBeFocused();
        await west.fill("123");
        await expect(alert).toHaveCount(0);
        await preview.hover();
        await page.mouse.down();
        await page.mouse.move(0, 0);
        await page.mouse.up();
        await expect(alert).toHaveCount(0);
      });

      test("late map bounds leave an active coordinate draft intact", async ({
        page,
      }) => {
        await mapFixture(page);
        const basemap = Promise.withResolvers<void>();
        await page.route(/\/basemap\.json-.*\.gz$/, async (route) => {
          await basemap.promise;
          await route.continue();
        });
        try {
          await page.goto("/?lang=en");
          await search(page);
          await expect(toolbar(page)).toBeVisible();
          const editor = await openFilter(page, "Area");
          const coordinates = coordinateGroup(page);
          const west = coordinates.getByLabel("West longitude");
          const east = coordinates.getByLabel("East longitude");
          await east.focus();
          await expect(east).toHaveValue("");

          basemap.resolve();
          const map = editor.getByRole("region", { name: "Search area map" });
          await expect(map.locator(".map-selection").first()).toBeVisible();
          const draw = editor.getByRole("button", { name: "Draw area" });
          await expect(draw).toBeEnabled();
          await expect(west).toHaveValue("");
          await east.fill("121");

          await draw.focus();
          await expect(west).not.toHaveValue("");
          await expect(east).toHaveValue("121");
        } finally {
          basemap.resolve();
        }
      });

      test("filter results, wrapping, empty results, and a challenged edit", async ({
        page,
      }) => {
        const capture = englishScreenshots(page, device, scheme);
        const selectedYear: SearchConditions = {
          ...conditions,
          time: { ...conditions.time!, start: "2090-01-01", end: "2090-12-31" },
        };
        let refuseEdit = false;
        await fixture(page, (route) => {
          const { query, edit } = route.request().postDataJSON();
          if (edit && refuseEdit) return route.fulfill(challenge);
          if (edit?.value?.group === "time")
            return reply(
              route,
              results({
                cards: [],
                relevant_count: null,
                applied_conditions: selectedYear,
              }),
            );
          const result = results({ facets });
          if (query === "Climate station data with a longer topic name") {
            result.state.topic = query;
          }
          return reply(route, result);
        });
        await page.route("**/api/access", (route) =>
          route.fulfill({ json: anonymousAccess }),
        );
        await page.addInitScript(() =>
          sessionStorage.setItem(
            "depositar.verification.redirectedAt",
            String(Date.now()),
          ),
        );
        await page.goto("/");
        await search(page, "Climate station data with a longer topic name");
        await expect(toolbar(page)).toBeVisible();
        await capture("conditions-results");
        const time = await openFilter(page, "Time");
        await time.getByLabel("End year").selectOption("2090");
        await time.getByLabel("Start year").selectOption("2090");
        const apply = time.getByRole("button", { name: "Apply" });
        await expect(apply).toBeEnabled();
        await apply.press("Enter");
        await expect(latest(page).locator(".result-total")).toContainText(
          "0 confirmed matches",
        );
        await expect(page.locator(".message.assistant").last()).toContainText(
          "No results match these filters. Try removing a filter.",
        );
        await expect(latest(page).getByText("Try fewer filters:")).toHaveCount(
          0,
        );
        await capture("conditions-wrapped", toolbar(page));
        const year = toolbar(page).getByRole("button", {
          name: "Edit filter: 2090",
        });
        await expect(year).toBeEnabled();
        await year.press("Enter");
        await expect(toolbar(page).getByLabel("Start year")).toBeFocused();
        await capture("conditions-empty");
        refuseEdit = true;
        await toolbar(page).getByLabel("Start year").selectOption("2089");
        await toolbar(page).getByRole("button", { name: "Apply" }).click();
        await expect(
          page.getByRole("button", { name: "Verify again" }),
        ).toBeVisible();
        await capture("verification-condition-edit");
      });

      test("paired format and time, excluded year and place notices", async ({
        page,
      }) => {
        const capture = englishScreenshots(page, device, scheme);
        await fixture(page, (route) => {
          const { query } = route.request().postDataJSON();
          const result = results();
          if (query === "Exclude 2022")
            result.notices = [{ text: "The excluded year wasn’t applied." }];
          if (query === "Exclude Taipei")
            result.notices = [
              {
                code: "place_exclusion_unapplied",
                params: { labels: [{ kind: "excluded", value: "Taipei" }] },
              },
            ];
          return reply(route, result);
        });
        await page.goto("/");
        await search(page, "Water monitoring in 2020–2025 in CSV format");
        await expect(
          toolbar(page).getByRole("button", { name: "Edit filter: 2020–2025" }),
        ).toBeVisible();
        await expect(
          toolbar(page).getByRole("button", { name: "Edit filter: CSV" }),
        ).toBeVisible();
        await capture("conditions-paired-options");
        await searchEnded(page);
        await search(page, "Exclude 2022");
        await latest(page).getByText("About these results").click();
        await expect(
          latest(page).getByText("The excluded year wasn’t applied."),
        ).toBeVisible();
        await capture("conditions-year-exclusion");
        await searchEnded(page);
        await search(page, "Exclude Taipei");
        await expect(
          latest(page).getByRole("button", {
            name: "Dismiss notice: exclude Taipei",
          }),
        ).toBeVisible();
        await capture("conditions-place-notice");
      });

      test("catalog filters, language evidence, and long publisher options", async ({
        page,
      }) => {
        const capture = englishScreenshots(page, device, scheme);
        await fixture(page, (route) => {
          const cards = sampleCards(5);
          cards[0].condition_parts.language = "match";
          cards[4].condition_parts.language = "unknown";
          cards[4].condition_status = "unknown";
          return reply(
            route,
            results({
              cards,
              facets: {
                ...facets,
                publisher: longPublishers.map((value) => ({ value, count: 1 })),
              },
              applied_conditions: {
                ...conditions,
                language: { mode: "any", include: ["zho"], exclude: [] },
              },
            }),
          );
        });
        await page.goto("/");
        await search(page);
        await expect(
          toolbar(page).getByRole("button", {
            name: /Edit filter: Language Chinese \(includes inferred\)/,
          }),
        ).toBeVisible();
        await latest(page)
          .getByRole("button", {
            name: "Show 3 more possible matches",
            exact: true,
          })
          .click();
        await capture("applied-language");
        await expect(
          latest(page).getByText("Inferred language: Chinese", { exact: true }),
        ).toBeVisible();
        await capture("card-language");
        const entries: [CatalogField, string, string][] = [
          ["publisher", "Publisher", "publisher"],
          ["data_type", "Data type", "type"],
          ["language", "Language", "language"],
        ];
        for (const [field, label, image] of entries) {
          const editor = await openFilter(page, label);
          await capture(`conditions-${image}`, toolbar(page));
          if (field === "publisher") {
            await capture("conditions-long-publisher", toolbar(page));
            for (const index of [0, 1, 2, 4])
              await editor
                .getByRole("checkbox", {
                  name: `${longPublishers[index]} 1 result`,
                  exact: true,
                })
                .press("Space");
            await expect(editor.getByRole("status")).toContainText(
              "too many filters",
            );
            await expect(
              editor.getByRole("button", { name: "Apply" }),
            ).toBeDisabled();
            await capture("conditions-over-budget", editor);
          }
        }
      });

      test("folded duplicates and catalog evidence", async ({ page }) => {
        const capture = englishScreenshots(page, device, scheme);
        await fixture(page, (route) => {
          const cards = sampleCards(4);
          for (const card of cards.slice(0, 2))
            card.presentation = {
              ...card.presentation,
              duplicate_key: "a".repeat(64),
            };
          const result = results({ cards });
          result.catalog_sources = [
            {
              name: "station-observations.csv",
              format: "CSV",
              url: "https://example.test/resource/station",
            },
          ];
          return reply(route, result);
        });
        await page.goto("/");
        await search(page);
        await expect(latest(page).locator(".result-card:visible")).toHaveCount(
          1,
        );
        await latest(page).getByText("1 duplicate dataset").click();
        await expect(latest(page).locator(".result-card:visible")).toHaveCount(
          2,
        );
        await expect(page.getByLabel("Catalog sources")).toBeVisible();
        await capture("catalog-evidence");
      });
    });
  }
}
