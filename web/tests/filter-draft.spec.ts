import { expect, test } from "@playwright/test";

import { resultSections } from "../src/search/result-sections";
import { searchEnded, submitWithEnter } from "./ask";
import {
  conditions,
  fixture,
  reply,
  results,
  sampleCards,
  search,
} from "./english-fixture";

test("a pending choice survives its row, and a new question ends it", async ({
  page,
}) => {
  const turns: unknown[] = [];
  await fixture(page, (route) => {
    turns.push(route.request().postDataJSON());
    return reply(route);
  });
  await page.goto("/?lang=en");
  await search(page);
  const bar = page.getByRole("group", { name: "Edit search filters" });
  const format = bar.getByRole("button", { name: "Edit filter: CSV" });
  await format.click();
  const pdf = bar.getByRole("checkbox", { name: "PDF" });
  await pdf.check();
  const prompt = bar.getByText("Apply or cancel your filter changes first.");
  for (const button of [
    format,
    bar.getByRole("button", { name: "Remove filter: 2020–2025" }),
  ]) {
    await button.click();
    await expect(prompt).toBeFocused();
    await expect(pdf).toBeChecked();
  }
  await submitWithEnter(page, "What about lakes?");
  await expect(bar.getByRole("form")).toHaveCount(0);
  await expect.poll(() => turns.length).toBe(2);
  expect(turns[1]).toMatchObject({ query: "What about lakes?" });
});

test("loading more and removing an offer require a filter decision", async ({
  page,
}) => {
  const turns: unknown[] = [];
  await fixture(page, (route) => {
    turns.push(route.request().postDataJSON());
    return reply(
      route,
      results({
        cards: sampleCards(10),
        relevant_count: 10,
        filter_suggestions: [{ group: "time", count: 2 }],
      }),
    );
  });
  await page.goto("/?lang=en");
  await search(page);
  const bar = page.getByRole("group", { name: "Edit search filters" });
  await bar.getByRole("button", { name: "Edit filter: CSV" }).click();
  const pdf = bar.getByRole("checkbox", { name: "PDF" });
  await pdf.check();
  for (const name of ["Show more results", /^Remove “2020/]) {
    await page.getByRole("button", { name }).click();
    await expect(
      bar.getByText("Apply or cancel your filter changes first."),
    ).toBeFocused();
    await expect(pdf).toBeChecked();
    expect(turns).toHaveLength(1);
  }
  await bar.getByRole("button", { name: "Cancel" }).click();
  await page.getByRole("button", { name: "Show more results" }).click();
  await expect.poll(() => turns.length).toBe(2);
});

test("English offers send the selected edit, not the displayed count", async ({
  page,
}) => {
  const empty = results({
    cards: [],
    relevant_count: null,
    filter_suggestions: [
      { group: "all", count: 2 },
      { group: "formats_include", count: 1 },
    ],
  });
  await fixture(page, (route) => reply(route, empty));
  await page.goto("/?lang=en");
  await search(page);
  await searchEnded(page, 1);
  const offers = page.locator(".results").last().locator(".relax-conditions");
  for (const [name, edit, searches] of [
    ["Remove “CSV”: 1 dataset", { op: "remove", id: "b".repeat(64) }, 2],
    ["Only “River water quality”: 2 datasets", { op: "topic_only" }, 3],
  ] as const) {
    const sent = page.waitForRequest("**/api/turn");
    await offers.getByRole("button", { name, exact: true }).click();
    expect((await sent).postDataJSON().edit).toEqual(edit);
    await searchEnded(page, searches);
  }
});

test("trying a search again requires a filter decision", async ({ page }) => {
  const turns: unknown[] = [];
  await fixture(page, (route) => {
    turns.push(route.request().postDataJSON());
    return reply(
      route,
      results({
        cards: [],
        relevant_count: null,
        warnings: ["vector_recall_unavailable"],
      }),
    );
  });
  await page.goto("/?lang=en");
  await search(page);
  const bar = page.getByRole("group", { name: "Edit search filters" });
  await bar.getByRole("button", { name: "Edit filter: CSV" }).click();
  const pdf = bar.getByRole("checkbox", { name: "PDF" });
  await pdf.check();
  const again = page.getByRole("button", { name: "Try this search again" });
  await again.click();
  await expect(bar.locator(".condition-pending")).toBeFocused();
  await expect(pdf).toBeChecked();
  expect(turns).toHaveLength(1);
  await bar.getByRole("button", { name: "Cancel" }).click();
  await again.click();
  await expect.poll(() => turns.length).toBe(2);
  expect(turns[1]).toMatchObject({ edit: { op: "repeat" } });
});

test("a filter without a choice is removed, but not before Apply", async ({
  page,
}) => {
  const edits: unknown[] = [];
  await fixture(page, (route) => {
    edits.push(route.request().postDataJSON().edit);
    return reply(route);
  });
  await page.goto("/?lang=en");
  await search(page);
  const bar = page.getByRole("group", { name: "Edit search filters" });
  const chip = bar.getByRole("button", { name: "Edit filter: CSV" });
  const csv = bar.getByRole("checkbox", { name: "CSV" });
  const apply = bar.getByRole("button", { name: "Apply and search" });
  const prompt = bar.getByText("Apply or cancel your filter changes first.");
  await chip.click();
  await expect(prompt).toHaveCount(0);
  await csv.uncheck();
  await bar.getByRole("button", { name: "Edit filter: 2020–2025" }).click();
  await expect(prompt).toBeFocused();
  await expect(csv).not.toBeChecked();
  await expect(bar.getByRole("button", { name: "Go to results" })).toHaveCount(
    0,
  );
  await page.keyboard.press("Escape");
  await expect(chip).toBeFocused();
  await chip.click();
  await csv.uncheck();
  await apply.click();
  await searchEnded(page, 2);
  await expect(page.locator(".message.user").last()).toContainText(
    "Remove filter: CSV",
  );

  await bar.getByRole("button", { name: "Edit filter: 2020–2025" }).click();
  for (const name of ["Start year", "End year"])
    await bar.getByLabel(name).selectOption("");
  await apply.click();
  await searchEnded(page, 3);
  expect(edits.slice(1)).toEqual([
    { op: "remove", id: "b".repeat(64) },
    { op: "remove", id: "a".repeat(64) },
  ]);
});

for (const [lang, text] of Object.entries({
  "zh-TW": {
    bar: "調整搜尋條件",
    pickers: [
      ["格式", "請至少選一項。"],
      ["時間", "請選起始或結束年份。"],
      ["地區", "請選一個地區。"],
    ],
    apply: "套用並搜尋",
    finish: "請先套用或取消目前的篩選變更。",
  },
  en: {
    bar: "Edit search filters",
    pickers: [
      ["Format", "Choose at least one."],
      ["Period", "Choose a start or an end year."],
      ["Place", "Choose an area."],
    ],
    apply: "Apply and search",
    finish: "Apply or cancel your filter changes first.",
  },
}))
  test(`a filter that can't be applied says what is missing (${lang})`, async ({
    page,
  }) => {
    const none = { ...conditions, time: null, formats: null };
    await fixture(page, (route) =>
      reply(route, results({ applied_conditions: none })),
    );
    await page.goto(`/?lang=${lang}`);
    await submitWithEnter(page, "River water quality");
    await searchEnded(page, 1);
    const bar = page.getByRole("group", { name: text.bar });
    const apply = bar.getByRole("button", { name: text.apply });
    const open = (name: string) =>
      bar.getByRole("button", { name, exact: true }).click();
    for (const [name, missing] of text.pickers) {
      // Nothing is chosen yet, so another panel can take its place.
      await open(name);
      await expect(bar.getByText(missing, { exact: true })).toBeVisible();
      await expect(apply).toBeDisabled();
      await expect(apply).toHaveAccessibleDescription(missing);
      await expect(bar.getByText(text.finish)).toHaveCount(0);
    }
    const [[format, missing], [period]] = text.pickers;
    await open(format);
    const pdf = bar.getByRole("checkbox", { name: "PDF" });
    await pdf.check();
    await expect(bar.getByText(missing)).toHaveCount(0);
    await expect(apply).toBeEnabled();
    await expect(apply).toHaveAccessibleDescription("");
    // The next step only shows for somebody who tries something else.
    const finish = bar.getByText(text.finish);
    await expect(finish).toHaveCSS("position", "absolute");
    expect((await finish.boundingBox())!.height).toBeLessThan(2);
    await open(period);
    await expect(finish).toBeFocused();
    await expect(finish).toHaveCSS("position", "static");
    expect((await finish.boundingBox())!.height).toBeGreaterThan(16);
    await pdf.uncheck();
    await open(period);
    await expect(bar.getByText(missing)).toBeFocused();
    await expect(apply).toBeDisabled();
  });

test("a resize preserves the edit and Escape focuses the visible trigger", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1280, height: 900 });
  await fixture(page, (route) =>
    reply(
      route,
      results({ applied_conditions: { ...conditions, formats: null } }),
    ),
  );
  await page.goto("/?lang=en");
  await search(page);
  const bar = page.getByRole("group", { name: "Edit search filters" });
  await bar.getByRole("button", { name: "Format", exact: true }).click();
  const pdf = bar.getByRole("checkbox", { name: "PDF" });
  await pdf.check();
  await page.setViewportSize({ width: 360, height: 640 });
  await expect(pdf).toBeChecked();
  await pdf.press("Escape");
  await expect(bar.getByRole("form")).toHaveCount(0);
  await expect(bar.getByRole("button", { name: /^Filters/ })).toBeFocused();
});

const formats = ["CSV", "PDF", "JSON", "ZIP"];

test("each side of a filter keeps its choice while the panel is open", async ({
  page,
}) => {
  const edits: unknown[] = [];
  const applied_conditions = {
    ...conditions,
    formats: { mode: "any" as const, include: ["CSV"], exclude: ["ZIP"] },
  };
  await fixture(page, (route) => {
    edits.push(route.request().postDataJSON().edit);
    return reply(route, results({ applied_conditions }), { formats });
  });
  await page.goto("/?lang=en");
  await search(page);
  const bar = page.getByRole("group", { name: "Edit search filters" });
  await bar.getByRole("button", { name: "Edit filter: CSV" }).click();
  const editor = bar.getByRole("form", { name: "Format", exact: true });
  const side = editor.getByRole("combobox", { name: "Format filter" });
  const chosen = () =>
    editor
      .getByRole("checkbox")
      .evaluateAll((boxes) =>
        (boxes as HTMLInputElement[]).map(
          ({ checked, labels }) =>
            labels![0].textContent + (checked ? " chosen" : ""),
        ),
      );
  const expectChosen = (values: string[]) =>
    expect.poll(chosen).toEqual(values);
  await expectChosen(["CSV chosen", "PDF", "JSON"]);
  await editor.getByRole("checkbox", { name: "PDF" }).check();
  await side.selectOption("exclude");
  await expectChosen(["PDF", "JSON", "ZIP chosen"]);
  await editor.getByRole("checkbox", { name: "JSON" }).check();
  await side.selectOption("include");
  await expectChosen(["CSV chosen", "PDF chosen", "JSON"]);
  await side.selectOption("exclude");
  await expectChosen(["PDF", "JSON chosen", "ZIP chosen"]);
  await editor.getByRole("button", { name: "Apply and search" }).click();
  await searchEnded(page, 2);
  expect(edits[1]).toMatchObject({
    op: "update",
    value: { group: "formats_exclude", values: ["ZIP", "JSON"] },
  });
});

for (const { lang, chip, field, exclude, apply, sent } of [
  {
    lang: "en",
    chip: "Edit filter: CSV",
    field: "Format",
    exclude: "Exclude",
    apply: "Apply and search",
    sent: "Exclude format",
  },
  {
    lang: "zh-TW",
    chip: "修改條件：CSV",
    field: "格式",
    exclude: "排除",
    apply: "套用並搜尋",
    sent: "排除格式",
  },
]) {
  test(`a filter panel has the name of its field, and sends the chosen side in ${lang}`, async ({
    page,
  }) => {
    const edits: unknown[] = [];
    await fixture(page, (route) => {
      edits.push(route.request().postDataJSON().edit);
      return reply(route);
    });
    await page.goto(`/?lang=${lang}`);
    await submitWithEnter(page, "River water quality");
    await searchEnded(page, 1);
    const bar = page.locator(".condition-tools");
    await bar.getByRole("button", { name: chip }).click();
    const editor = bar.getByRole("form", { name: field, exact: true });
    await editor.getByRole("combobox").first().selectOption({ label: exclude });
    await expect(editor).toBeVisible();
    await editor.getByRole("checkbox", { name: "PDF" }).check();
    await editor.getByRole("button", { name: apply }).click();
    await searchEnded(page, 2);
    expect(edits[1]).toMatchObject({
      op: "add",
      value: { group: "formats_exclude", values: ["PDF"] },
    });
    await expect(page.locator(".message.user .message-text").last()).toHaveText(
      sent,
    );
  });

  test(`no button is wider than its row with large text in ${lang}`, async ({
    page,
  }) => {
    await page.setViewportSize({ width: 320, height: 780 });
    await fixture(page, (route) => reply(route));
    await page.goto(`/?lang=${lang}`);
    await page.addStyleTag({ content: "html { font-size: 200% }" });
    await submitWithEnter(page, "River water quality");
    await searchEnded(page, 1);
    await page
      .locator(".condition-tools")
      .getByRole("button", { name: chip })
      .click();
    const wide = await page
      .locator(".primary-action, .condition-editor .pill")
      .evaluateAll((buttons) =>
        buttons
          .filter((button) => {
            const row = button.parentElement!.getBoundingClientRect();
            const { left, right } = button.getBoundingClientRect();
            return (
              left < row.left - 1 ||
              right > row.right + 1 ||
              button.scrollWidth > button.clientWidth
            );
          })
          .map(({ textContent }) => textContent),
      );
    expect(wide).toEqual([]);
  });
}

test("on a phone, the question box waits below an open filter", async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await fixture(page, (route) => reply(route));
  await page.goto("/?lang=en");
  await search(page);
  const bar = page.getByRole("group", { name: "Edit search filters" });
  const box = page.locator(".composer-area");
  // A click doesn't move the box away, unlike the keyboard.
  await bar.getByRole("button", { name: "Edit filter: CSV" }).click();
  await bar.getByRole("checkbox", { name: "PDF" }).click();
  const apply = bar.getByRole("button", { name: "Apply and search" });
  const isOnTop = () =>
    apply.evaluate((button) => {
      button.scrollIntoView({ block: "end" });
      const { left, top, width, height } = button.getBoundingClientRect();
      const [x, y] = [left + width / 2, top + height / 2];
      return button.contains(document.elementFromPoint(x, y));
    });
  expect(await isOnTop()).toBe(true);
  await expect(box).not.toBeInViewport();
  await bar.getByRole("button", { name: "Cancel" }).click();
  await expect(box).toBeInViewport();
});

test("the last slot announces the limit and leaves both actions in view", async ({
  page,
}) => {
  await page.setViewportSize({ width: 360, height: 640 });
  await fixture(page, (route) =>
    reply(route, results(), {
      formats: ["CSV", "PDF", "JSON", "ZIP", "XML", "TXT", "XLS", "XLSX"],
    }),
  );
  await page.goto("/?lang=en");
  await search(page);
  const bar = page.getByRole("group", { name: "Edit search filters" });
  await bar.getByRole("button", { name: "Edit filter: CSV" }).click();
  const editor = bar.getByRole("form");
  const status = editor.getByRole("status");
  const pdf = editor.getByRole("checkbox", { name: "PDF" });
  const json = editor.getByRole("checkbox", { name: "JSON" });
  const zip = editor.getByRole("checkbox", { name: "ZIP" });
  await pdf.check();
  await expect(status).toHaveText("");
  await json.check();
  await expect(status).toHaveText(
    "You’ve reached the limit. Remove one first.",
  );
  await expect(status).toBeVisible();
  await expect(status).toHaveAttribute("aria-atomic", "true");
  await expect(zip).toBeDisabled();
  for (const name of ["Apply and search", "Cancel"])
    await expect(editor.getByRole("button", { name })).toBeInViewport();
  await pdf.uncheck();
  await expect(status).toHaveText("");
  await expect(zip).toBeEnabled();
});

test("switching pickers requires a decision and Apply uses the last change", async ({
  page,
}) => {
  const edits: unknown[] = [];
  await fixture(page, (route) => {
    edits.push(route.request().postDataJSON().edit);
    return reply(route);
  });
  await page.goto("/?lang=en");
  await search(page);
  const toolbar = page.locator(".condition-tools");
  const time = toolbar.getByRole("button", { name: "Edit filter: 2020–2025" });
  const format = toolbar.getByRole("button", { name: "Edit filter: CSV" });
  const apply = toolbar.getByRole("button", { name: "Apply and search" });
  await time.click();
  await toolbar.getByLabel("End year").selectOption("2022");
  await format.click();
  await expect(toolbar.getByLabel("End year")).toHaveValue("2022");
  await expect(
    toolbar.getByText("Apply or cancel your filter changes first."),
  ).toBeFocused();
  await toolbar.getByRole("button", { name: "Cancel" }).click();
  await expect(time).toBeFocused();
  await format.click();
  await toolbar.getByRole("checkbox", { name: "PDF" }).check();
  await expect(apply).toBeEnabled();
  await time.click();
  await expect(toolbar.getByRole("checkbox", { name: "PDF" })).toBeChecked();
  await page.keyboard.press("Escape");
  await expect(format).toBeFocused();
  await time.click();
  await expect(toolbar.getByLabel("End year")).toHaveValue("2025");
  await toolbar.getByLabel("End year").selectOption("2023");
  await expect(apply).toBeEnabled();
  await apply.press("Enter");
  await expect(toolbar.locator("form")).toHaveCount(0);
  expect(edits.at(-1)).toMatchObject({
    op: "update",
    value: { group: "time", start_year: 2020, end_year: 2023 },
  });
});

test("a copy with a confirmed year stands for the one without", () => {
  const [first, second, other] = sampleCards(3);
  first.presentation = second.presentation = { duplicate_key: "a".repeat(64) };
  first.condition_parts.time = other.condition_parts.time = "unknown";
  first.condition_status = other.condition_status = "unknown";
  const replySearch = {
    applied_conditions: {
      ...conditions,
      time: { ...conditions.time!, start: "2035-01-01", end: "2035-12-31" },
    },
    condition_counts: { match: 1, unknown: 2, outside: 0, not_checked: 0 },
    relevant_count: 3,
    warnings: [],
    cards: [first, second, other],
  };
  const sections = resultSections(replySearch);
  expect(sections.primary).toEqual([1]);
  expect(sections.pending).toEqual([2]);
  expect(sections.folds).toBe(true);
});
