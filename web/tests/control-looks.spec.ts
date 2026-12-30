import type { Page, Route } from "@playwright/test";
import { expect, test } from "@playwright/test";

import {
  ask,
  askForError,
  composerReady,
  openDetails,
  openDownloads,
  openPanel,
  pressEnter,
  searchEnded,
  switchCompared,
} from "./ask";
import {
  fixture,
  reply,
  response,
  results,
  sampleCards,
} from "./english-fixture";

/** How a control may look: its fill and lines, its corners and its text. */
const looks = [
  "filled, round, 16px", // .primary-action
  "outlined, round, 16px", // .pill
  "outlined and tinted, round, 16px", // .pill that is open or chosen
  "tinted, round, 16px", // .condition-control
];
/** A control that can't be used now has a faint line and gray words. */
const unusableLooks = [
  "faintly outlined and gray, round, 16px, gray words", // .primary-action
  "faintly outlined, round, 16px, gray words", // .pill
];
/** Only a link has no shape. */
const linkLook = "underlined, square, 16px";
/** The open menu is one plain list, and its rows are as wide as the menu. */
const plain = ", square, 16px";

// The name of the site and the title of a dataset are headings that happen to
// be links. The map brings its own controls, and the arrow is a part of the
// question box. The credits of the map and the footer have smaller text.
const OTHERS =
  ".brand-mark, h3 a, h4 a, th a, .leaflet-container a, .map-attribution a, .composer button, .site-footer a";
// In these rows, a link looks like the buttons beside it.
const ROWS = ".header-actions, .card-actions, .notice-actions";

async function controls(page: Page) {
  return page.locator("body").evaluate(
    (body, { others, rows }) => {
      const color = (token: string) => {
        const swatch = document.createElement("span");
        swatch.style.color = `var(${token})`;
        body.append(swatch);
        const value = getComputedStyle(swatch).color;
        swatch.remove();
        return value;
      };
      const clear = "rgba(0, 0, 0, 0)";
      const fills: Record<string, string> = {
        [color("--action")]: "filled",
        [color("--surface")]: "",
        [color("--tint")]: "tinted",
        [color("--subtle")]: "gray",
        [clear]: "",
      };
      const lines: Record<string, string> = {
        [color("--line-strong")]: "outlined",
        [color("--accent")]: "outlined",
        [color("--line")]: "faintly outlined",
      };

      function lookOf(element: Element) {
        // The name and the cross of a filter share one shape.
        const shape = element.closest(".condition-control") ?? element;
        const style = getComputedStyle(shape);
        const fill = fills[style.backgroundColor] ?? style.backgroundColor;
        const line = style.borderTopColor;
        const outline =
          style.borderTopWidth === "0px" || line === clear || shape !== element
            ? ""
            : (lines[line] ?? `outlined ${line}`);
        const underline =
          style.textDecorationLine === "none" ? "" : "underlined";
        const radius = parseFloat(style.borderTopLeftRadius);
        return [
          [outline, fill, underline].filter(Boolean).join(" and "),
          radius === 0
            ? "square"
            : radius >= 22
              ? "round"
              : `radius ${String(radius)}`,
          getComputedStyle(element).fontSize,
        ].join(", ");
      }

      return [...body.querySelectorAll("a[href], button, summary")]
        .filter(
          (element) =>
            !element.matches(others) &&
            element.checkVisibility({ visibilityProperty: true }),
        )
        .map((element) => {
          const { width, height } = element.getBoundingClientRect();
          // The number of a source has more room than its text takes.
          const room = getComputedStyle(element, "::after");
          return {
            name: (
              element.getAttribute("aria-label") ?? element.textContent
            ).trim(),
            // A link that waits for the keyboard takes no place until then.
            shown: width > 1 && height > 1,
            height: Math.max(height, parseFloat(room.height) || 0),
            look: lookOf(element),
            isGray: getComputedStyle(element).color === color("--muted"),
            // A link in a row with buttons has their shape.
            isLink: element.matches("a") && !element.closest(rows),
            inMenu: Boolean(element.closest(".export-panel")),
            unusable: element.matches(
              ":disabled, [aria-disabled='true']:not([aria-pressed='true'])",
            ),
          };
        })
        .filter(({ shown }) => shown);
    },
    { others: OTHERS, rows: ROWS },
  );
}

const strange = (found: Awaited<ReturnType<typeof controls>>) =>
  found.filter(({ look, isGray, isLink, inMenu, unusable }) => {
    if (inMenu) return look !== plain;
    if (unusable)
      return !unusableLooks.includes(look + (isGray ? ", gray words" : ""));
    return !looks.includes(look) && !(isLink && look === linkLook);
  });

async function checkLooks(page: Page, state: string) {
  const found = await controls(page);
  expect(found.length, state).toBeGreaterThan(2);
  expect
    .soft(
      strange(found),
      `${state}: use .primary-action, .pill or .condition-control, and .text-action only for a link`,
    )
    .toEqual([]);
  // The links of another page stand in its text.
  const isPage = state.startsWith("/");
  if (page.viewportSize()!.width < 640)
    expect
      .soft(
        found.filter(
          ({ height, isLink }) => height < 44 && !(isPage && isLink),
        ),
        `${state}: too low for a finger`,
      )
      .toEqual([]);
}

const facets = {
  publisher: [{ value: "River Monitoring Center", count: 5 }],
  licence: [{ value: "cc-by", count: 3 }],
  language: [{ value: "eng", count: 4 }],
};

async function answer(route: Route) {
  const { query } = route.request().postDataJSON();
  if (query === "Suggest a café name")
    return reply(route, {
      ...response("rejected", ""),
      message: { code: "off_topic", params: {} },
      search_anyway: "a".repeat(64),
    });
  if (query === "Nothing")
    return reply(
      route,
      results({
        cards: [],
        relevant_count: 0,
        filter_suggestions: [{ group: "time", count: 2 }],
      }),
    );
  if (query === "Error")
    return route.fulfill({
      status: 503,
      json: { error: { code: "public_entry_maintenance" } },
    });
  const result = results({ cards: sampleCards(5), facets });
  result.notices = [{ text: "The excluded year wasn’t applied." }];
  result.search_words = {
    your_words: "river water quality",
    translation: "河川水質",
    translation_unavailable: false,
    also_looked_for: ["stream water quality"],
    preferred_place: [],
    missing_phrases: [],
  };
  return reply(route, result);
}

for (const [device, viewport] of Object.entries({
  desktop: { width: 1280, height: 900 },
  phone: { width: 390, height: 844 },
})) {
  test(`every control has one of the looks on a ${device}`, async ({
    page,
  }) => {
    await page.setViewportSize(viewport);
    await fixture(page, answer);
    await page.goto("/?lang=en");
    await composerReady(page);
    await checkLooks(page, "home");
    await ask(page, "River water quality");
    const list = page.locator(".results").last();
    await expect(list.locator(".overview-cite")).toHaveCount(1);
    await checkLooks(page, "result");

    await openPanel(page, "Search words");
    await list.getByText("About these results").press("Enter");
    await pressEnter(list.locator(".more-results-toggle"));
    const card = list.locator(".result-card").first();
    await openDetails(card);
    await pressEnter(card.getByRole("button", { name: /^Not relevant/ }));
    await expect(
      card.getByRole("button", { name: /^Reported/ }),
    ).toBeDisabled();
    await openDownloads(page);
    await checkLooks(page, "everything open");
    await page.keyboard.press("Escape");

    await switchCompared(card);
    await switchCompared(list.locator(".result-card").nth(1));
    await pressEnter(card.getByRole("button", { name: "Compare these 2" }));
    await expect(page.getByRole("dialog")).toBeVisible();
    await checkLooks(page, "comparison");
    await page.keyboard.press("Escape");

    await openPanel(page, "Licence");
    await expect(
      page.getByRole("button", { name: "Apply and search" }),
    ).toBeDisabled();
    await checkLooks(page, "filter that can't be applied");
    await openPanel(page, "Place");
    await expect(page.getByRole("button", { name: "Draw area" })).toBeEnabled();
    await checkLooks(page, "map");

    await ask(page, "Nothing");
    await expect(
      page.getByRole("button", { name: /^Remove “2020–2025”/ }),
    ).toBeVisible();
    await page.locator(".previous-results > summary").press("Enter");
    await checkLooks(page, "no results below an earlier search");

    await ask(page, "Suggest a café name");
    await checkLooks(page, "no search");
    await askForError(page, "Error");
    await expect(page.getByRole("button", { name: /again/ })).not.toHaveCount(
      0,
    );
    await checkLooks(page, "error");

    for (const path of [
      "/help",
      "/privacy",
      "/dataset/00000000-0000-0000-0000-000000000002",
    ]) {
      await page.goto(`${path}?lang=en`);
      await expect(page.locator("h1:visible")).toHaveCount(1);
      await checkLooks(page, path);
    }
  });
}

test("the files of a card need no button to be read", async ({ page }) => {
  const id = (digit: string) =>
    [8, 4, 4, 4, 12].map((length) => digit.repeat(length)).join("-");
  const file = (digit: string, name: string) => ({
    name,
    resource_id: id(digit),
    url: `https://example.test/dataset/water-0/resource/${id(digit)}`,
  });
  const cards = sampleCards(2);
  cards[0].resource_context = [
    {
      ...file("1", "levels.csv"),
      format: "CSV",
      columns: ["Date", "Station", "Level"],
      matching_columns: [2],
      excerpt: "",
    },
    {
      ...file("2", "methods.pdf"),
      format: "PDF",
      columns: [],
      excerpt: "How the gauges read the level of the river.",
    },
  ];
  await fixture(page, (route) => reply(route, results({ cards })));
  await page.goto("/?lang=en");
  await ask(page, "River water quality");
  const card = page.locator(".result-card").first();
  await openDetails(card);
  const files = card.locator(".resource-contexts");
  await expect(files.locator(".resource-context > p")).toHaveText([
    "Column names: Date, Station, Matching column: Level",
    "Excerpt: How the gauges read the level of the river.",
  ]);
  await expect(files.locator("button, summary, details")).toHaveCount(0);
});

test("a control with a look of its own is found", async ({ page }) => {
  await fixture(page, answer);
  await page.goto("/?lang=en");
  await ask(page, "River water quality");
  await searchEnded(page, 1);
  await page.mouse.move(0, 0);
  expect(strange(await controls(page))).toEqual([]);
  for (const [css, look] of [
    ["border-radius: 8px", "outlined, radius 8, 16px"],
    ["font-size: 14px", "outlined, round, 14px"],
    ["border: 0", ", round, 16px"],
    ["background: rgb(1, 2, 3)", "outlined and rgb(1, 2, 3), round, 16px"],
  ]) {
    const style = await page.addStyleTag({
      content: `.result-export > summary { ${css} !important; }`,
    });
    expect(strange(await controls(page))).toMatchObject([
      { name: "Download and share▾", look },
    ]);
    await style.evaluate((node) => {
      (node as Element).remove();
    });
  }

  // Only a link outside of a row may have a line instead of a shape.
  for (const [selector, line, look] of [
    [".card-toggle", "none", ", square, 16px"],
    [".card-toggle", "underline", "underlined, square, 16px"],
    [".help-link", "underline", "underlined, square, 16px"],
  ]) {
    const control = page.locator(selector).first();
    await control.evaluate((node, decoration) => {
      node.setAttribute("style", `all: unset; text-decoration: ${decoration}`);
    }, line);
    expect(strange(await controls(page))).toMatchObject([{ look }]);
    await control.evaluate((node) => {
      node.removeAttribute("style");
    });
  }
  expect(strange(await controls(page))).toEqual([]);
});

test("a ticked box has the colour of the main buttons", async ({ page }) => {
  await fixture(page, (route) =>
    reply(route, results({ cards: sampleCards(2), relevant_count: 2 })),
  );
  await page.goto("/?lang=en");
  await ask(page, "River water quality");
  const tools = page.locator(".condition-tools");
  await tools.getByRole("button", { name: "Edit filter: CSV" }).click();
  await tools.getByRole("checkbox", { name: "PDF" }).check();
  const color = await tools
    .getByRole("button", { name: "Apply and search" })
    .evaluate((button) => getComputedStyle(button).backgroundColor);
  for (const box of await page.locator("input[type=checkbox]").all())
    await expect(box).toHaveCSS("accent-color", color);
});
