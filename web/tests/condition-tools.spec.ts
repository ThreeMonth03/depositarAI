import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";
import type { Locator, Page } from "@playwright/test";
import type { ConditionEdit, Reply } from "../src/api";

const toolbar = (page: Page) =>
  page.getByRole("group", { name: "調整搜尋條件" });
const relax = (page: Page) => page.getByRole("group", { name: "放寬條件" });
const byName = (page: Page, name: string) =>
  toolbar(page).getByRole("button", { name, exact: true });
const output = "test-results/ui-preview";

async function turn(page: Page, action: () => Promise<void>): Promise<Reply> {
  const pending = page.waitForResponse(
    (response) =>
      new URL(response.url()).pathname === "/api/turn" &&
      response.request().method() === "POST",
  );
  await action();
  const response = await pending;
  expect(response.ok()).toBe(true);
  const sent = response.request().postDataJSON();
  const reply: Reply = await response.json();
  const tools = await response.headerValue("X-Search-Condition-Tools");
  if (tools) reply.condition_tools = JSON.parse(tools);
  if (sent.edit) {
    expect(sent).not.toHaveProperty("query");
    expect(sent).not.toHaveProperty("state");
    expect(reply.result.timing_ms).not.toHaveProperty("scope");
    expect(reply.result.timing_ms).not.toHaveProperty("conversation_plan");
  }
  return reply;
}

async function firstSearch(page: Page) {
  await page.goto("/");
  await page.getByRole("textbox", { name: "搜尋或追問" }).fill("氣候");
  await turn(page, () =>
    page.getByRole("button", { name: "送出搜尋" }).click(),
  );
  await expect(toolbar(page)).toBeVisible();
}

async function apply(page: Page) {
  const submit = byName(page, "套用");
  await expect(submit).toBeEnabled();
  return turn(page, () => submit.press("Enter"));
}

async function setYears(page: Page, year: string) {
  const start = toolbar(page).getByLabel("起始年份");
  const end = toolbar(page).getByLabel("結束年份");
  await start.selectOption(year);
  await end.selectOption(year);
  return apply(page);
}

function expectTime(reply: Reply, year: string) {
  expect(reply.result.state.time).toEqual({
    start: `${year}-01-01`,
    end: `${year}-12-31`,
  });
  expect(reply.result.search?.applied_conditions?.time).toMatchObject(
    reply.result.state.time!,
  );
}

function expectFormats(reply: Reply, include: string[], exclude: string[]) {
  const formats =
    include.length || exclude.length ? { mode: "any", include, exclude } : null;
  expect(reply.result.state.formats).toEqual(formats);
  if (formats)
    expect(reply.result.search?.applied_conditions?.formats).toEqual(formats);
  else
    expect(reply.result.search?.applied_conditions?.formats ?? null).toBeNull();
}

test("condition tools edit and rerun the committed search through both HTTP APIs", async ({
  page,
}) => {
  await firstSearch(page);
  await byName(page, "時間").press("Enter");
  await expect(toolbar(page).getByLabel("起始年份")).toBeFocused();
  const empty = await setYears(page, "2090");
  expectTime(empty, "2090");
  expect(empty.result.search?.cards).toHaveLength(0);
  await expect(relax(page).getByRole("button")).toHaveText(["不限年份"]);

  let removal: ConditionEdit | undefined;
  page.on("request", (request) => {
    if (new URL(request.url()).pathname === "/api/turn")
      removal = request.postDataJSON().edit;
  });
  const relaxed = await turn(page, () =>
    byName(page, "不限年份").press("Enter"),
  );
  expect(removal).toEqual({
    op: "remove",
    id: empty.condition_tools?.ids.time,
  });
  expect(relaxed.result.state.time).toBeNull();
  expect(relaxed.result.search?.cards.length).toBeGreaterThan(0);
  await expect(relax(page)).toHaveCount(0);

  await byName(page, "時間").click();
  expectTime(await setYears(page, "2024"), "2024");
  await byName(page, "修改條件：2024 年").press("Enter");
  await expect(toolbar(page).getByLabel("結束年份")).toHaveValue("2024");
  expectTime(await setYears(page, "2023"), "2023");

  await byName(page, "格式").click();
  await toolbar(page)
    .getByRole("checkbox", { name: "CSV", exact: true })
    .check();
  expectFormats(await apply(page), ["CSV"], []);

  const csv = byName(page, "修改條件：CSV");
  await csv.press("Enter");
  await expect(toolbar(page).getByLabel("符合方式")).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(csv).toBeFocused();
  await csv.press("Enter");
  await toolbar(page)
    .getByRole("checkbox", { name: "CSV", exact: true })
    .uncheck();
  await toolbar(page)
    .getByRole("checkbox", { name: "JSON", exact: true })
    .check();
  expectFormats(await apply(page), ["JSON"], []);

  await byName(page, "格式").click();
  await toolbar(page)
    .getByRole("combobox", { name: /^格式條件/ })
    .selectOption("exclude");
  await toolbar(page)
    .getByRole("checkbox", { name: "PDF", exact: true })
    .check();
  expectFormats(await apply(page), ["JSON"], ["PDF"]);
  await byName(page, "修改條件：不含 PDF").press("Enter");
  await toolbar(page)
    .getByRole("checkbox", { name: "PDF", exact: true })
    .uncheck();
  await toolbar(page)
    .getByRole("checkbox", { name: "ZIP", exact: true })
    .check();
  expectFormats(await apply(page), ["JSON"], ["ZIP"]);

  await byName(page, "修改條件：JSON").focus();
  await page.keyboard.press("Tab");
  const remove = byName(page, "移除條件：JSON");
  await expect(remove).toBeFocused();
  const removed = await turn(page, () => remove.press("Enter"));
  expectFormats(removed, [], ["ZIP"]);
  expectTime(removed, "2023");
  expect(removed.result.state.topic).toBe("氣候");
});

async function capture(page: Page, name: string, region: Locator) {
  await page.evaluate(() => document.fonts.ready);
  await region.screenshot({
    path: `${output}/conditions-${name}.png`,
    animations: "disabled",
  });
}

for (const [device, viewport] of Object.entries({
  desktop: { width: 1280, height: 900 },
  mobile: { width: 360, height: 800 },
})) {
  for (const colorScheme of ["light", "dark"] as const) {
    test(`condition tools and zero-result suggestions on ${device} in ${colorScheme}`, async ({
      page,
    }) => {
      await page.setViewportSize(viewport);
      await page.emulateMedia({ colorScheme });
      await firstSearch(page);
      await byName(page, "格式").click();
      await toolbar(page)
        .getByRole("checkbox", { name: "CSV", exact: true })
        .check();
      await apply(page);
      await expect(byName(page, "移除條件：CSV")).toBeVisible();
      const prefix = `${device}-${colorScheme}`;
      await capture(page, `${prefix}-results`, page.locator(".results").last());
      await byName(page, "時間").press("Enter");
      await setYears(page, "2090");
      await expect(relax(page)).toContainText("沒有找到符合的資料，可以試試：");
      await expect(relax(page).getByRole("button")).toHaveText([
        "不限年份",
        "移除 CSV 條件",
      ]);
      const [time, format] = await Promise.all([
        byName(page, "時間").boundingBox(),
        byName(page, "格式").boundingBox(),
      ]);
      expect(format?.y).toBe(time?.y);
      const chipMetrics = await toolbar(page)
        .locator(".condition-chip")
        .evaluateAll((chips) =>
          chips.map((chip) => [
            getComputedStyle(chip).fontSize,
            chip.getBoundingClientRect().height,
          ]),
        );
      expect(chipMetrics).toHaveLength(3);
      expect(new Set(chipMetrics.map((metric) => metric.join("/"))).size).toBe(
        1,
      );
      await byName(page, "修改條件：2090 年").press("Enter");
      await expect(toolbar(page).getByLabel("起始年份")).toBeFocused();
      expect(
        await page.evaluate(() => document.documentElement.scrollWidth),
      ).toBeLessThanOrEqual(viewport.width);
      const audit = await new AxeBuilder({ page })
        .include(".results:last-of-type")
        .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"])
        .analyze();
      expect(audit.violations).toEqual([]);
      await capture(page, `${prefix}-empty`, page.locator(".results").last());
    });
  }
}
