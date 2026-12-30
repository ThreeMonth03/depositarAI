import AxeBuilder from "@axe-core/playwright";
import type { Page } from "@playwright/test";
import { expect, test } from "@playwright/test";

import type { Reply } from "../src/api/endpoints";
import choices from "../src/generated/choices";
import { pauseClock } from "./access-fixture";
import { composerReady, submitWithEnter } from "./ask";
import {
  apply,
  byName,
  filterToggle,
  firstSearch,
  openList,
  toolbar,
  turn,
} from "./condition-fixture";

const always = ["時間", "地區", "格式", "授權", "取得方式"];
const others = ["發布者", "資料類型", "語言"];
const more = (page: Page) => byName(page, "更多");

async function expectButtons(page: Page, shown: string[], hidden: string[]) {
  for (const name of shown) await expect(byName(page, name)).toBeVisible();
  for (const name of hidden) await expect(byName(page, name)).toHaveCount(0);
}

test("the page needs no line of its own for a condition of the table", async ({
  page,
}) => {
  // No condition is special: only the length of a list decides about its box.
  const lists = {
    publisher: 6,
    data_type: 7,
    language: 6,
    licence: 7,
    file_access: 6,
  };
  expect(Object.keys(lists)).toEqual(Object.keys(choices.zh.catalogNames));
  await page.route("**/api/turn", async (route) => {
    const response = await route.fetch();
    const reply: Reply = await response.json();
    reply.result.search!.facets = Object.fromEntries(
      Object.entries(lists).map(([field, length]) => [
        field,
        Array.from({ length }, (_, index) => ({
          value: `測試值 ${index + 1}`,
          count: 1,
        })),
      ]),
    );
    await route.fulfill({ response, json: reply });
  });
  await firstSearch(page, "樣本觀測");
  for (const [field, length] of Object.entries(lists)) {
    const name = choices.zh.catalogNames[field as keyof typeof lists];
    await openList(page, name);
    const list = toolbar(page).getByRole("group", { name: `要包含的${name}` });
    await expect(list.getByRole("checkbox")).toHaveCount(length);
    // The box comes as soon as a list is too long to be seen as a whole.
    const long = length > 6;
    expect(
      await list.evaluate((node) => node.scrollHeight > node.clientHeight),
    ).toBe(long);
    const box = toolbar(page).getByRole("searchbox");
    await expect(box).toHaveCount(long ? 1 : 0);
    if (!long) continue;
    await expect(box).toHaveAccessibleName(`搜尋${name}`);
    await expect(box).toBeFocused();
    await box.fill("值 3");
    await expect(list.getByRole("checkbox")).toHaveCount(1);
    await expect(box).toBeVisible();
    // A checked value counts, so another word may not hide it.
    await list.getByRole("checkbox").check();
    await box.fill("值 5");
    await expect(list.getByRole("checkbox")).toHaveCount(2);
    await expect(list.getByRole("checkbox", { checked: true })).toHaveCount(1);
    await byName(page, "取消").click();
  }

  const zh = Object.values(choices.zh.catalogNames);
  const en = Object.values(choices.en.catalogNames).map((name) =>
    name.toLowerCase(),
  );
  for (const [locale, names] of [
    ["zh-TW", `${zh.slice(0, -1).join("、")}和${zh.at(-1)}`],
    ["en", `${en.slice(0, -1).join(", ")} or ${en.at(-1)}`],
  ]) {
    await page.goto(`/help?lang=${locale}#conditions`);
    const help = page.locator('section[aria-labelledby="conditions"]');
    await expect(help).toContainText(names);
    const { catalogNames, examples } =
      locale === "en" ? choices.en : choices.zh;
    for (const [field, example] of Object.entries(examples)) {
      const name = catalogNames[field as keyof typeof lists];
      await expect(
        help.getByRole("row", { name: `${name} ${example}` }),
      ).toBeVisible();
    }
  }
});

test("the list of data types shows names and no codes", async ({ page }) => {
  await page.route("**/api/turn", async (route) => {
    const response = await route.fetch();
    const reply: Reply = await response.json();
    reply.result.search!.facets = {
      data_type: [
        { value: "doc", count: 3 },
        { value: "Survey", count: 1 },
      ],
    };
    await route.fulfill({ response, json: reply });
  });
  await firstSearch(page, "樣本觀測");
  await openList(page, "資料類型");
  const list = toolbar(page).getByRole("form");
  // Another site can have words of its own.
  for (const name of ["文件 3 筆", "Survey 1 筆"])
    await expect(list.getByRole("checkbox", { name })).toBeVisible();
});

test("typing announces matches separately from checked options", async ({
  page,
}) => {
  await pauseClock(page);
  await page.route("**/api/turn", async (route) => {
    const response = await route.fetch();
    const reply: Reply = await response.json();
    reply.result.search!.facets = {
      publisher: Array.from({ length: 12 }, (_, index) => ({
        value: `測試值 ${index + 1}`,
        count: 1,
      })),
    };
    await route.fulfill({ response, json: reply });
  });
  await firstSearch(page, "樣本觀測");
  await openList(page, "發布者");
  const editor = toolbar(page).getByRole("form");
  const box = editor.getByRole("searchbox");
  const status = editor.locator(".facet-status");
  await expect(status).toHaveAttribute("role", "status");
  await editor.getByRole("checkbox").last().check();
  await box.fill("測試");
  await box.fill("值 1");
  await expect(status).toHaveText("");
  await page.clock.runFor(300);
  await expect(status).toHaveText("4 個選項符合，已選 1 個。");
  await box.fill("值 3");
  await box.fill("無");
  await expect(status).toHaveText("沒有符合的選項，已選 1 個。");
  await expect(editor.getByRole("checkbox")).toHaveCount(1);
  await page.clock.runFor(300);
  await expect(status).toHaveText("沒有符合的選項，已選 1 個。");
  await box.fill("值 3");
  await expect(status).toHaveText("");
  await page.clock.runFor(300);
  await expect(status).toHaveText("1 個選項符合，已選 1 個。");
  // Another lookup with the same count must empty the live region first.
  await box.fill("值 4");
  await expect(status).toHaveText("");
  await page.clock.runFor(300);
  await expect(status).toHaveText("1 個選項符合，已選 1 個。");
  await box.clear();
  await expect(status).toHaveText("");
  await box.fill("值 1");
  await expect(status).toHaveText("");
  await page.clock.runFor(300);
  await expect(status).toHaveText("4 個選項符合，已選 1 個。");
});

test("the other conditions are behind one button, also for the keyboard", async ({
  page,
}) => {
  await firstSearch(page, "樣本觀測");
  await expectButtons(page, [...always, "更多"], others);
  await expect(more(page)).toHaveAttribute("aria-expanded", "false");

  await more(page).focus();
  await page.keyboard.press("Space");
  await expect(more(page)).toHaveAttribute("aria-expanded", "true");
  await expectButtons(page, [...always, "更多", ...others], []);
  // The next stop of the keyboard is the first button that came.
  await page.keyboard.press("Tab");
  await expect(byName(page, others[0])).toBeFocused();

  // The first Escape closes the list, and the second one the other buttons.
  await page.keyboard.press("Enter");
  await expect(toolbar(page).getByRole("form")).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(toolbar(page).getByRole("form")).toHaveCount(0);
  await expect(byName(page, others[0])).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(more(page)).toBeFocused();
  await expectButtons(page, [...always, "更多"], others);

  // A list can't stay open after its button is gone.
  await openList(page, others[1]);
  await more(page).click();
  await expect(toolbar(page).getByRole("form")).toHaveCount(0);
  await openList(page, "取得方式");
  await more(page).click();
  await expect(toolbar(page).getByRole("form")).toBeVisible();
});

test("search and a set filter stay visible in forced colors", async ({
  page,
}) => {
  await page.emulateMedia({ forcedColors: "active" });
  await page.goto("/");
  const form = page.getByRole("search");
  const box = form.getByRole("textbox");
  const send = form.getByRole("button");
  await box.fill("樣本觀測");
  await expect(form).toHaveCSS("border-top-style", "solid");
  await expect(form).toHaveCSS("border-top-width", "1px");
  await expect(form).toHaveCSS("outline-style", "solid");
  await expect(form).toHaveCSS("outline-width", "2px");
  await expect(send).toBeEnabled();
  await expect(send).toBeVisible();
  await expect(send).not.toHaveCSS(
    "color",
    await send.evaluate((button) => getComputedStyle(button).backgroundColor),
  );

  await turn(page, () => box.press("Enter"));
  await openList(page, "語言");
  await toolbar(page).getByRole("checkbox", { name: "英文 3 筆" }).check();
  await apply(page);
  const chip = byName(page, "修改條件：語言 英文");
  await expect(chip).toBeVisible();
  await expect(chip).not.toHaveCSS(
    "color",
    await chip.evaluate((button) => getComputedStyle(button).backgroundColor),
  );
  await chip.press("Tab");
  const remove = byName(page, "移除條件：語言 英文");
  await expect(remove).toBeFocused();
  await expect(remove).toHaveCSS("outline-style", "solid");
  await expect(remove).toHaveCSS("outline-width", "2px");
});

test("a condition that is set stands once, and its label changes it", async ({
  page,
}) => {
  await firstSearch(page, "樣本觀測");
  const publisher = "測試氣候中心";
  await openList(page, "發布者");
  await toolbar(page)
    .getByRole("checkbox", { name: publisher + " 2 筆" })
    .check();
  await apply(page);
  const rest = ["資料類型", "語言"];
  const label = byName(page, "修改條件：發布者 " + publisher);
  await expect(label).toBeVisible();
  await expect(more(page)).toHaveAttribute("aria-expanded", "false");
  await expectButtons(page, [...always, "更多"], others);
  await more(page).click();
  await expectButtons(page, [...always, "更多", ...rest], ["發布者"]);
  await more(page).click();

  // The label is the first stop of the keyboard, and the cross the next one.
  await label.focus();
  await page.keyboard.press("Tab");
  await expect(byName(page, "移除條件：發布者 " + publisher)).toBeFocused();
  await page.keyboard.press("Shift+Tab");
  await page.keyboard.press("Enter");
  await expect(label).toHaveAttribute("aria-expanded", "true");
  const list = toolbar(page).getByRole("form");
  await expect(list).toHaveAccessibleName("發布者");
  const own = list.getByRole("checkbox", { name: publisher });
  await expect(own).toBeChecked();
  await page.keyboard.press("Escape");
  await expect(label).toBeFocused();

  // The same panel also takes what the search leaves out.
  await label.press("Enter");
  const side = list.getByRole("combobox", { name: "發布者條件" });
  await side.selectOption("exclude");
  await expect(own).toHaveCount(0);
  await side.selectOption("include");
  await expect(own).toBeChecked();
  await side.selectOption("exclude");
  const other = list.getByRole("checkbox", { name: "觀測研究室" });
  await other.check();
  const both = await apply(page);
  expect(both.result.state.publisher).toMatchObject({
    include: [publisher],
    exclude: ["觀測研究室"],
  });
  const labels = toolbar(page).getByRole("button", { name: /^修改條件/ });
  await expect(labels).toHaveCount(2);
  await expect(byName(page, "發布者")).toHaveCount(0);

  // Each label opens the side that it names.
  await labels.last().click();
  await expect(side).toHaveValue("exclude");
  await expect(other).toBeChecked();
  await page.keyboard.press("Escape");

  // The button comes back with the last label, and the keyboard goes on.
  for (const left of [1, 0]) {
    const cross = toolbar(page).getByRole("button", { name: /^移除條件/ });
    await turn(page, () => cross.first().press("Enter"));
    await expect(labels).toHaveCount(left);
  }
  await expectButtons(page, [...always, "更多"], others);
  await expect(
    page.getByRole("heading", { name: "搜尋結果" }).last(),
  ).toBeFocused();
});

test("datasets without a file can be left out, by button and by question", async ({
  page,
}) => {
  const first = await firstSearch(page, "樣本觀測");
  expect(first.result.search?.facets?.file_access).toEqual([
    { value: "available", count: 3 },
    { value: "none", count: 1 },
    { value: "on_request", count: 1 },
  ]);
  await openList(page, "取得方式");
  await toolbar(page)
    .getByRole("checkbox", { name: "有提供檔案 3 筆" })
    .check();
  const { result } = await apply(page);
  expect(result.state.file_access?.include).toEqual(["available"]);
  expect(result.search?.cards).toHaveLength(3);
  await expect(byName(page, "修改條件：取得方式 有提供檔案")).toBeVisible();
  expect(result.search?.cards.some((card) => card.notes)).toBe(false);

  for (const [message, include] of [
    ["不限取得方式", undefined],
    ["只要可以下載的", ["available"]],
  ] as const) {
    await composerReady(page);
    const reply = await turn(page, () => submitWithEnter(page, message));
    expect(reply.result.state.file_access?.include).toEqual(include);
  }
});

test("a condition that the catalog knows nothing about has no button", async ({
  page,
}) => {
  let known = ["publisher", "data_type", "language", "licence"];
  await page.route("**/api/turn", async (route) => {
    const response = await route.fetch();
    const reply: Reply = await response.json();
    const facets = Object.entries(reply.result.search!.facets!);
    reply.result.search!.facets = Object.fromEntries(
      facets.filter(([field]) => known.includes(field)),
    );
    await route.fulfill({ response, json: reply });
  });
  const missing = ["取得方式"];
  await firstSearch(page, "樣本觀測");
  await expectButtons(page, ["時間", "地區", "格式", "授權", "更多"], missing);
  await more(page).click();
  await expectButtons(page, others, missing);
  await page.setViewportSize({ width: 390, height: 844 });
  await filterToggle(page).click();
  await expectButtons(page, ["授權", ...others], missing);

  // Without any other condition, only what is known about the list is there.
  await page.setViewportSize({ width: 1280, height: 900 });
  known = ["licence"];
  await firstSearch(page, "樣本觀測");
  await more(page).click();
  await expectButtons(page, ["授權", "時間軸"], [...missing, ...others]);
});

const texts = {
  "zh-TW": { more: "更多", other: "語言", box: "搜尋或追問" },
  en: { more: "More", other: "Language", box: "Search or ask a follow-up" },
};
for (const language of ["zh-TW", "en"] as const)
  for (const width of [360, 768, 1280])
    for (const colorScheme of ["light", "dark"] as const)
      test(`the row of conditions: ${language} ${width} ${colorScheme}`, async ({
        page,
      }) => {
        const text = texts[language];
        await page.setViewportSize({ width, height: 900 });
        await page.emulateMedia({ colorScheme });
        await page.goto(`/?lang=${language}`);
        const box = page.getByRole("textbox", { name: text.box });
        await box.fill("樣本觀測");
        await expect(
          page.getByRole("search").getByRole("button"),
        ).toBeEnabled();
        await turn(page, () => box.press("Enter"));
        const row = page.locator(".condition-tools");
        const capture = (state: string) =>
          page.screenshot({
            path: `test-results/ui-preview/row-${language}-${width}-${colorScheme}-${state}.png`,
            fullPage: true,
            animations: "disabled",
          });
        await capture("closed");

        const phone = width < 640;
        const name = phone ? /^(篩選|Filters)/ : text.more;
        await row.getByRole("button", { name, exact: !phone }).click();
        const other = row.getByRole("button", {
          name: text.other,
          exact: true,
        });
        await expect(other).toBeVisible();
        // On a phone, one button for more is enough.
        await expect(
          row.getByRole("button", { name: text.more, exact: true }),
        ).toHaveCount(phone ? 0 : 1);
        for (const button of await row.getByRole("button").all()) {
          const size = (await button.boundingBox())!;
          expect(size.height).toBeGreaterThanOrEqual(phone ? 44 : 28);
          expect(size.width).toBeGreaterThanOrEqual(44);
        }
        expect(
          await page.evaluate(() => document.documentElement.scrollWidth),
        ).toBe(width);
        const audit = await new AxeBuilder({ page })
          .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"])
          .analyze();
        expect(audit.violations).toEqual([]);
        await capture("open");
        for (const link of await page.locator(".card-note a").all())
          expect((await link.boundingBox())!.height).toBeGreaterThanOrEqual(
            phone ? 44 : 28,
          );

        // The label of a condition that is set takes the place of its button.
        await other.click();
        await row.getByRole("checkbox").first().check();
        const submit = row.locator(".primary-action");
        await expect(submit).toBeEnabled();
        await turn(page, () => submit.press("Enter"));
        await expect(row.locator(".condition-control")).toHaveCount(1);
        const set = row.locator(".condition-control button");
        await expect(set).toHaveCount(2);
        await expect(set.first()).toHaveAccessibleName(
          /^(修改條件|Edit filter)/,
        );
        for (const target of await set.all()) {
          const { width: across, height } = (await target.boundingBox())!;
          expect(Math.min(across, height)).toBeGreaterThanOrEqual(
            phone ? 44 : 24,
          );
        }
        const toggle = row.getByRole("button", { name, exact: !phone });
        if ((await toggle.getAttribute("aria-expanded")) === "false")
          await toggle.click();
        await expect(other).toHaveCount(0);
        await toggle.click();
        await capture("set");
      });
