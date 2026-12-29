import type { Page, Route } from "@playwright/test";
import { expect, test } from "@playwright/test";

import {
  ask,
  askForError,
  openDetails,
  openDownloads,
  openPanel,
  pressEnter,
  searchEnded,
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
  "underlined, square, 16px", // .text-action
  "tinted, round, 16px", // .condition-control
];
/** The open menu is one plain list, and its rows are as wide as the menu. A
 * .text-action that can't be used now has no line either. */
const plain = ", square, 16px";

// The name of the site and the title of a dataset are headings that happen to
// be links.
const NAMES = ".brand-mark, h3 a, h4 a";

async function controls(page: Page) {
  return page
    .locator(".site-header, .transcript")
    .evaluateAll((parts, names) => {
      const color = (token: string) => {
        const swatch = document.createElement("span");
        swatch.style.color = `var(${token})`;
        document.body.append(swatch);
        const value = getComputedStyle(swatch).color;
        swatch.remove();
        return value;
      };
      const clear = "rgba(0, 0, 0, 0)";
      const fills: Record<string, string> = {
        [color("--action")]: "filled",
        [color("--surface")]: "",
        [color("--tint")]: "tinted",
        [clear]: "",
      };
      const lines = [color("--line-strong"), color("--accent")];

      function lookOf(element: Element) {
        // The name and the cross of a filter share one shape.
        const shape = element.closest(".condition-control") ?? element;
        const style = getComputedStyle(shape);
        const fill = fills[style.backgroundColor] ?? style.backgroundColor;
        const line = style.borderTopColor;
        const outline =
          style.borderTopWidth === "0px" || line === clear || shape !== element
            ? ""
            : lines.includes(line)
              ? "outlined"
              : `outlined ${line}`;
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

      return parts
        .flatMap((node) => [
          ...node.querySelectorAll("a[href], button, summary"),
        ])
        .filter(
          (element) =>
            !element.matches(names) &&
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
            inMenu: Boolean(element.closest(".export-panel")),
            unusable: element.matches(":disabled, [aria-disabled='true']"),
          };
        })
        .filter(({ shown }) => shown);
    }, NAMES);
}

const strange = (found: Awaited<ReturnType<typeof controls>>) =>
  found.filter(({ look, inMenu, unusable }) =>
    inMenu
      ? look !== plain
      : !looks.includes(look) && !(unusable && look === plain),
  );

async function checkLooks(page: Page, state: string) {
  const found = await controls(page);
  expect(found.length, state).toBeGreaterThan(4);
  expect
    .soft(
      strange(found),
      `${state}: use .primary-action, .pill, .text-action or .condition-control`,
    )
    .toEqual([]);
  if (page.viewportSize()!.width < 640)
    expect
      .soft(
        found.filter(({ height }) => height < 44),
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
  test(`the controls have four looks on a ${device}`, async ({ page }) => {
    await page.setViewportSize(viewport);
    await fixture(page, answer);
    await page.goto("/?lang=en");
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

    await openPanel(page, "Format");
    await checkLooks(page, "filter editor");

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
  });
}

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
});
