import { expect, test } from "@playwright/test";

import type { CsvResourceContext } from "../src/generated/public-types";
import { ask } from "./ask";
import { fixture, reply, results, sampleCards } from "./english-fixture";
import { sendOverview } from "./fixture-replies";

function valueResults(header: string) {
  const cards = sampleCards(5);
  cards.forEach((card, index) => {
    const id = "11111111-1111-4111-8111-11111111111" + String(index);
    const file: CsvResourceContext = {
      resource_id: id,
      name: `water-${String(index)}.csv`,
      format: "CSV",
      url: `https://data.depositar.io/dataset/water/resource/${id}`,
      columns: ["Station", "Date", header],
      matching_columns: [1, 2],
      excerpt: "",
    };
    if (index < 2)
      file.csv_layout = {
        encoding: "utf-8",
        header_line: 1,
        separator: ",",
        column_count: 22,
        positions: [1, 4, 20],
        certain: index === 0,
      };
    card.resource_context = [file];
  });
  cards[0].title = "Field notes";
  return results({ cards, relevant_count: 4 });
}

for (const [lang, first, other, followup, title, column, button] of [
  [
    "en",
    "What was the average water temperature in Taipei in 2020?",
    "Find bird surveys",
    "Calculate the average water temperature in 2021",
    "Files that may have the answer",
    "Column 20",
    "Generate AI summary",
  ],
  [
    "zh-TW",
    "2020 年台北的平均水溫是多少？",
    "找鳥類調查資料",
    "幫我計算 2021 年的平均水溫",
    "可能含有答案的檔案",
    "第 20 欄",
    "產生 AI 摘要",
  ],
]) {
  test(`value searches offer a summary only on request in ${lang}`, async ({
    page,
  }) => {
    const header = lang === "en" ? "Water temperature" : "水溫";
    const requests: unknown[] = [];
    await fixture(page, (route) => {
      const { version } = route.request().postDataJSON();
      const result = valueResults(header);
      if (version === 1) return reply(route, result);
      result.notices = [{ code: "value_not_answered", params: {} }];
      result.followup_notice = {
        code:
          version === 3
            ? "file_contents_unavailable"
            : "direct_value_unavailable",
        params: {},
      };
      return reply(route, result);
    });
    await page.route("**/api/overview", async (route) => {
      requests.push(route.request().postDataJSON());
      await sendOverview(route, {
        version: route.request().postDataJSON().version,
        overview: {
          status: "ok",
          sentences: [{ text: header, sources: [1] }],
        },
      });
    });
    await page.goto("/?lang=" + lang);
    const panel = page.getByRole("region", { name: title });
    const offer = page.getByRole("button", { name: button });
    await ask(page, first);
    await expect(offer).toBeVisible();
    const links = panel.getByRole("link");
    await expect(links).toHaveCount(3);
    for (const [index, link] of (await links.all()).entries()) {
      const name = `water-${String(index)}.csv`;
      await expect(link).toContainText(name);
      const original = page.locator(".result-card").getByRole("link", {
        name,
      });
      const href = await original.getAttribute("href");
      expect(href).toBeTruthy();
      await expect(link).toHaveAttribute("href", href!);
    }
    await expect(panel).toContainText(column);
    await expect(panel.getByText(column, { exact: false })).toHaveCount(1);
    await expect(panel).not.toContainText("Station");
    await expect(panel).toContainText(header);
    await expect(panel).not.toContainText(
      lang === "en" ? "Column 3" : "第 3 欄",
    );
    expect(requests).toEqual([]);
    await ask(page, other);
    await expect(page.locator(".overview-cite")).toHaveCount(1);
    await expect(panel).toHaveCount(0);
    await ask(page, first);
    await expect(panel).toBeVisible();
    await ask(page, followup);
    await expect(panel).toBeVisible();
    await expect(offer).toBeVisible();
    expect(requests).toEqual([expect.objectContaining({ version: 2 })]);
    await offer.click();
    await expect(page.locator(".overview-cite:visible")).toHaveCount(1);
    expect(requests[1]).toMatchObject({ version: 4, manual: true });
  });
}

test("a short summary below the files gives its rest back at once", async ({
  page,
}) => {
  const arrival = Promise.withResolvers<void>();
  await fixture(page, (route) => {
    const result = valueResults("Water temperature");
    result.notices = [{ code: "value_not_answered", params: {} }];
    return reply(route, result);
  });
  await page.route("**/api/overview", async (route) => {
    await arrival.promise;
    await sendOverview(route, {
      version: 1,
      overview: {
        status: "ok",
        sentences: [{ text: "Rivers.", sources: [1] }],
      },
    });
  });
  await page.goto("/?lang=en");
  await ask(page, "What was the average water temperature in Taipei?");
  await page.getByRole("button", { name: "Generate AI summary" }).click();
  const place = page.locator(".overview[data-reserved]");
  await expect(place).toHaveAttribute("data-reserved", "true");
  // The pointer is on the summary, so nothing below it is in use.
  await place.hover();
  arrival.resolve();
  await expect(place).toContainText("Rivers.");
  await expect(place).toHaveAttribute("data-reserved", "false");
});

test("a file without a name still has words to click", async ({ page }) => {
  await fixture(page, (route) => {
    const result = valueResults("Water temperature");
    result.search!.cards[0].resource_context[0].name = " ";
    result.notices = [{ code: "value_not_answered", params: {} }];
    return reply(route, result);
  });
  await page.goto("/?lang=en");
  await ask(page, "What was the average water temperature in Taipei?");
  const links = page
    .getByRole("region", { name: "Files that may have the answer" })
    .getByRole("link");
  await expect(links.first()).toHaveAccessibleName("View source file");
  await expect(links.nth(1)).toHaveAccessibleName("water-1.csv");
});

test("no matching header leaves only the manual summary offer", async ({
  page,
}) => {
  await fixture(page, (route) => {
    const result = valueResults("Temperature");
    for (const card of result.search!.cards.slice(0, 4)) {
      const file = card.resource_context[0];
      if (file.format === "CSV") delete file.matching_columns;
    }
    result.notices = [{ code: "value_not_answered", params: {} }];
    return reply(route, result);
  });
  await page.goto("/?lang=en");
  await ask(page, "What was the average temperature?");
  await expect(
    page.getByRole("button", { name: "Generate AI summary" }),
  ).toBeVisible();
  await expect(
    page.getByRole("region", { name: "Files that may have the answer" }),
  ).toHaveCount(0);
  await expect(page.locator(".result-card:visible")).toHaveCount(4);
});
