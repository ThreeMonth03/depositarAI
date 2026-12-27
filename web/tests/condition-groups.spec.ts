import AxeBuilder from "@axe-core/playwright";
import type { Page } from "@playwright/test";
import { expect, test } from "@playwright/test";

import type {
  Card,
  Reply,
  SearchConditions,
  TurnResult,
} from "../src/api/endpoints";
import type {
  PublicOverviewReply,
  PublicSession,
  PublicTurnReply,
} from "../src/generated/public-types";
import { getMessages } from "../src/locale";
import { gap } from "../src/result-conditions";
import { resultSections } from "../src/search/result-sections";
import { privateAccess } from "./access-fixture";
import { ask, submitWithEnter } from "./ask";

type Search = NonNullable<TurnResult["search"]>;
// reply overrides the turn result around the search, e.g. its status.
type Turn = Partial<Search> &
  Pick<Reply, "interaction"> & { cards: Card[]; reply?: Partial<TurnResult> };

// Scripted by query; applied time uses the API's whole-day endpoints.
async function mockTurns(page: Page, turns: Record<string, Turn>) {
  await page.route("**/api/**", (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (path === "/api/access") return route.fulfill({ json: privateAccess });
    if (path === "/api/session")
      return route.fulfill({
        json: {
          token: "groups-test-session",
          version: 0,
          expires_in: 1800,
          max_turns: 20,
        } satisfies PublicSession,
      });
    if (path === "/api/interactions") return route.fulfill({ status: 204 });
    const body = request.postDataJSON();
    if (path === "/api/overview")
      return route.fulfill({
        json: {
          version: body.version,
          overview: { status: "none", sentences: [] },
        } satisfies PublicOverviewReply,
      });
    if (!turns[body.query]) throw new Error(`unscripted query: ${body.query}`);
    const { reply, interaction, ...turn } = turns[body.query];
    return route.fulfill({
      json: {
        version: body.version + 1,
        context_used: { reference_date: "2026-12-06", timezone: "Asia/Taipei" },
        interaction,
        result: {
          status: "ok",
          message: { text: "搜尋完成" },
          state: { topic: "河川水質", time: null, formats: null },
          timing_ms: { total: 10 },
          ...reply,
          search: {
            relevant_count: null,
            warnings: [],
            ...turn,
          },
        },
      } satisfies PublicTurnReply,
    });
  });
}

function applied(
  start: string | null,
  end: string | null,
  csv = false,
): SearchConditions {
  return {
    time:
      start || end
        ? {
            start,
            end,
            field: "data_coverage",
            relation: "overlaps",
            endpoints: "inclusive",
          }
        : null,
    place: null,
    formats: csv ? { mode: "any", include: ["CSV"], exclude: [] } : null,
  };
}

function card(
  id: string,
  parts: Card["condition_parts"],
  {
    formats = ["CSV"],
    coverage = "complete",
  }: { formats?: string[]; coverage?: "complete" | "absent" } = {},
): Card {
  const values = Object.values(parts);
  return {
    dataset_id: id,
    title: `資料集 ${id}`,
    url: `https://data.depositar.io/dataset/${id}`,
    snippet: "合成資料集說明",
    organization_title: "測試資料機構",
    resource_formats: formats,
    resource_context: [],
    temporal_coverage:
      coverage === "complete"
        ? { start: "2020", end: "2025", status: "complete" }
        : { start: null, end: null, status: "absent" },
    condition_status:
      values.length === 0
        ? "not_checked"
        : values.includes("unknown")
          ? "unknown"
          : "match",
    condition_parts: parts,
  };
}

const latest = (page: Page) => page.locator(".results").last();
const answer = (page: Page) => page.locator(".message.assistant").last();
const notice = (page: Page) => latest(page).locator(".condition-notice");
const reason = (page: Page) =>
  notice(page).locator(".result-details > p").last();

function mixedMapSearch(locale = "zh-TW"): Search {
  const en = locale === "en";
  const both: Card["condition_parts"] = { time: "match", place: "match" };
  const missingTime = (id: string) =>
    card(id, { ...both, time: "unknown" }, { coverage: "absent" });
  const missingLocation = (id: string) =>
    card(id, { ...both, place: "unknown" });
  const names = en
    ? [
        "River water quality readings",
        "River sampling records",
        "Water monitoring archive",
        "Reservoir water levels",
        "Water sampling forms",
        "Water supply records",
        "Reservoir water levels copy",
      ]
    : [
        "河川水質監測紀錄",
        "河川採樣紀錄",
        "水質監測資料彙整",
        "水庫水位資料",
        "水質採樣表單",
        "供水紀錄",
        "水庫水位資料副本",
      ];
  const archive = {
    ...card("reservoir-levels", both),
    presentation: { duplicate_key: "a".repeat(64) },
  };
  const cards = [
    card("river-water-quality", both),
    missingTime("river-sampling"),
    missingLocation("monitoring-archive"),
    archive,
    missingTime("sampling-forms"),
    missingLocation("water-supply"),
    { ...archive, dataset_id: "reservoir-levels-copy" },
  ].map((item, index) => ({
    ...item,
    title: names[index],
    organization_title: en ? "Water Research Center" : "水環境研究中心",
    snippet: "",
    coverage_counties:
      item.condition_parts.place === "match" ? ["63000"] : undefined,
    url: `https://data.depositar.io/dataset/${item.dataset_id}`,
  }));
  return {
    cards,
    applied_conditions: {
      ...applied("2024-03-01", "2024-03-31"),
      place: "county:63000",
    },
    relevant_count: 3,
    warnings: [],
  };
}

test.describe("resultSections", () => {
  test("counts each map group once and explains a partial district", () => {
    const search = mixedMapSearch();
    const named: Card = {
      ...search.cards[2],
      coverage_source: "text",
      coverage_counties: ["63000"],
    };
    const cards = search.cards.with(2, named);
    const sections = resultSections({ ...search, cards });
    expect(sections.locationCount).toBe(4);
    expect(sections.unknownLocationCount).toBe(2);
    expect(gap(named, "place")).toBe(getMessages().placeFromText);
    expect(gap(search.cards[5], "place")).toBe(getMessages().placeMissing);
  });

  test("only actual area filters separate unconfirmed locations", () => {
    const search = {
      cards: [
        card("inside", { place: "match" }),
        card("unconfirmed", { place: "unknown" }),
      ],
      relevant_count: null,
      warnings: [],
    };
    for (const place of ["region:北部", "near:10002", "prefer:10002"]) {
      const sections = resultSections({
        ...search,
        applied_conditions: { ...applied(null, null), place },
      });
      const preferred = place.startsWith("prefer:");
      expect(sections.primary).toEqual(preferred ? [0, 1] : [0]);
      expect(sections.noLocation).toEqual(preferred ? [] : [1]);
    }
  });

  test("applies the relevance cut before conditions and counts representatives", () => {
    const search = mixedMapSearch();
    const {
      primary,
      pending,
      noLocation,
      weaker,
      duplicates,
      shortCount,
      countLabel,
      unknownLocationCount,
    } = resultSections(search);
    expect({
      primary,
      pending,
      noLocation,
      weaker,
      unknownLocationCount,
    }).toEqual({
      primary: [0],
      pending: [1],
      noLocation: [2],
      weaker: [3, 4, 5],
      unknownLocationCount: 2,
    });
    expect(duplicates.get(3)).toEqual([6]);
    expect(pending.length + noLocation.length + weaker.length).toBe(5);
    const fewer = resultSections({
      ...search,
      cards: search.cards.slice(0, 3),
    });
    expect(shortCount).toBe(fewer.shortCount);
    expect(countLabel).toContain("3");
    expect(fewer.countLabel).toContain("2");
  });

  test("folds a weaker copy under the unconfirmed card that comes first", () => {
    const search = mixedMapSearch();
    const cards = search.cards.with(1, {
      ...search.cards[1],
      presentation: search.cards[3].presentation,
    });
    const sections = resultSections({ ...search, cards });
    expect(sections).toMatchObject({ pending: [1], weaker: [4, 5] });
    expect(sections.duplicates.get(1)).toEqual([3, 6]);
    const mixed = cards.with(2, {
      ...cards[2],
      presentation: cards[3].presentation,
    });
    // Only the group with no known location counts against the map.
    expect(
      resultSections({ ...search, cards: mixed }).unknownLocationCount,
    ).toBe(1);
  });

  test("honors the comparison range and unscored searches", () => {
    const search = mixedMapSearch();
    const compared = resultSections(search, 5);
    expect(compared.shortCount).toBe(
      "2 " + getMessages().resultCountGeneral(2),
    );
    expect(compared.countLabel).toContain("3");
    expect(compared).toMatchObject({
      primary: [0, 3],
      pending: [1, 4],
      noLocation: [2],
      weaker: [5],
      unknownLocationCount: 2,
    });
    expect(resultSections({ ...search, relevant_count: null })).toMatchObject({
      primary: [0, 3],
      pending: [1, 4],
      noLocation: [2, 5],
      weaker: [],
      unknownLocationCount: 2,
    });
    expect(
      resultSections({ ...search, applied_conditions: null }),
    ).toMatchObject({
      primary: [0, 1, 2],
      pending: [],
      noLocation: [],
      weaker: [3, 4, 5],
      unknownLocationCount: 0,
    });
  });
});

for (const locale of ["zh-TW", "en"] as const)
  for (const [device, viewport] of Object.entries({
    desktop: { width: 1440, height: 900 },
    mobile: { width: 390, height: 844 },
  }))
    for (const colorScheme of ["light", "dark"] as const)
      test(`more possible matches: ${locale} ${device} ${colorScheme}`, async ({
        page,
      }) => {
        const en = locale === "en";
        const query = en ? "River water quality" : "河川水質";
        await page.setViewportSize(viewport);
        await page.emulateMedia({ colorScheme, reducedMotion: "reduce" });
        const fixture = mixedMapSearch(locale);
        const proofs = fixture.cards.map((_, index) =>
          String(index).repeat(32),
        );
        await mockTurns(page, {
          [query]: {
            ...fixture,
            reply: { state: { topic: query, time: null, formats: null } },
            interaction: { answer: "a".repeat(32), cards: proofs },
          },
        });
        await page.goto(`/?lang=${locale}`);
        await expect(page.locator("html")).toHaveAttribute("lang", locale);
        const input = page.getByRole("textbox", {
          name: en ? "Search or ask a follow-up" : "搜尋或追問",
        });
        await input.fill(query);
        await submitWithEnter(page);
        const results = latest(page);
        const capture = async (state: string) => {
          await page.evaluate(() => document.fonts.ready.then(() => undefined));
          await results.screenshot({
            path: `test-results/ui-preview/more-results-${locale}-${device}-${colorScheme}-${state}.png`,
            animations: "disabled",
          });
        };
        const ranks = results.locator(".card-rank:visible");
        await expect(ranks).toHaveText(["01"]);
        await expect(results.locator(".result-total")).toContainText(
          en ? "1 close match" : "1 筆較相關",
        );
        await expect(results.locator(".result-context")).toContainText(
          en
            ? "4 in the selected city or county · 2 not clear"
            : "縣市範圍內 4 筆 · 無法確認 2 筆",
        );
        const disclosure = results.locator(".more-results");
        const toggle = disclosure.getByRole("button", {
          name: en
            ? "Show 2 datasets with unconfirmed conditions and 3 less relevant datasets"
            : "查看 2 筆條件待確認、3 筆與主題較不相關的資料集",
          exact: true,
        });
        await expect(results.locator(".more-results-toggle")).toHaveCount(1);
        await expect(toggle).toHaveAttribute("aria-expanded", "false");
        await capture("collapsed");
        await toggle.press("Enter");
        await expect(toggle).toHaveAttribute("aria-expanded", "true");
        await expect(toggle).toBeFocused();
        const sections = disclosure.getByRole("region");
        await expect(sections.getByRole("heading", { level: 3 })).toHaveText(
          en
            ? [
                "Conditions not confirmed",
                "Not clear whether they cover this area",
                "Possible matches",
              ]
            : ["條件無法確認", "無法確認是否涵蓋這個範圍", "可能相關"],
        );
        await expect(sections.locator(":scope > p")).toHaveText(
          en
            ? [
                "Coverage dates are missing.",
                "No area is listed that could be confirmed.",
                "These datasets are a looser match for your search.",
              ]
            : [
                "資料沒有標示涵蓋時間。",
                "資料沒有標示可確認的地區。",
                "這些資料集和你的主題關聯較低。",
              ],
        );
        await expect(sections.nth(0).locator(".card-rank")).toHaveText(["02"]);
        await expect(sections.nth(1).locator(".card-rank")).toHaveText(["03"]);
        const weak = sections.nth(2);
        await expect(weak.locator(".card-rank:visible")).toHaveText([
          "04",
          "05",
          "06",
        ]);
        await expect(weak.locator(".unknown > summary")).toHaveText(
          en ? "Unconfirmed: time" : "時間待確認",
        );
        await expect(weak.locator(".chip-details > summary")).toHaveText(
          en ? "Area not confirmed" : "地區待確認",
        );
        await expect(ranks).toHaveText(["01", "02", "03", "04", "05", "06"]);
        await toggle.blur();
        await capture("expanded");
        expect(
          await page.evaluate(() => document.documentElement.scrollWidth),
        ).toBeLessThanOrEqual(viewport.width);
        const { violations } = await new AxeBuilder({ page })
          .include(".results")
          .analyze();
        expect(violations).toEqual([]);
        const duplicate = weak.getByText(
          en ? "1 duplicate dataset" : "另有 1 筆相同資料",
          { exact: true },
        );
        await duplicate.press("Enter");
        await expect(weak.locator(".card-rank:visible")).toHaveText([
          "04",
          "07",
          "05",
          "06",
        ]);
        if (!en && device === "desktop" && colorScheme === "light") {
          await page
            .context()
            .route("https://data.depositar.io/dataset/**", (route) =>
              route.fulfill({ status: 204 }),
            );
          const weakCard = weak.getByRole("article").filter({
            has: page.getByRole("link", { name: "水質採樣表單" }),
          });
          const report = () => page.waitForRequest("**/api/interactions");
          const [feedback] = await Promise.all([
            report(),
            weakCard.getByRole("button", { name: "回報不相關" }).click(),
          ]);
          expect(feedback.postDataJSON()).toMatchObject({
            action: "not_relevant",
            dataset_id: "sampling-forms",
            rank: 5,
            proof: proofs[4],
          });
          const [click] = await Promise.all([
            report(),
            weakCard.getByRole("link").press("Enter"),
          ]);
          expect(click.postDataJSON()).toMatchObject({
            action: "result_click",
            dataset_id: "sampling-forms",
            rank: 5,
            proof: proofs[4],
          });
        }
        await toggle.press("Space");
        await expect(toggle).toHaveAttribute("aria-expanded", "false");
        await expect(ranks).toHaveText(["01"]);
      });

test("shows one disclosure for omitted conditions and none for applied filters", async ({
  page,
}) => {
  await page.setViewportSize({ width: 320, height: 780 });
  const confirmed = {
    applied_conditions: applied("2020-01-01", "2025-12-31", true),
    cards: [card("confirmed", { time: "match", formats: "match" })],
  };
  await mockTurns(page, {
    applied: {
      ...confirmed,
      reply: {
        notices: [
          {
            code: "calendar_converted",
            params: { value: "民國109年", date: "2020", inferred: false },
          },
        ],
      },
    },
    partial: {
      ...confirmed,
      reply: {
        notices: [
          omitted(["英文"]),
          {
            code: "place_exclusion_unapplied",
            params: {
              labels: ["台北市", "新北市"].map((value) => ({
                kind: "excluded",
                value,
              })),
            },
          },
          omitted(["PDF", "偏好測站資料", "JSON"]),
          { code: "preference_unapplied", params: {} },
        ],
      },
    },
    literal: {
      ...confirmed,
      reply: {
        notices: [
          omitted([
            "Change the lower coverage bound for the selected records to 2042-11-29",
          ]),
        ],
      },
    },
  });
  await page.goto("/");
  await ask(page, "applied");
  await expect(notice(page)).toHaveCount(0);
  await expect(latest(page).locator(".more-results")).toHaveCount(0);
  await expect(latest(page).locator(".condition-chip").first()).toBeVisible();
  await expect(latest(page).locator(".calendar-note")).toBeHidden();
  await latest(page).locator(".diagnostics summary").click();
  await expect(latest(page).locator(".calendar-note")).toContainText("2020");
  await expect(latest(page).locator(".applied-item").first()).toBeVisible();

  await ask(page, "partial");
  await expect(notice(page)).toHaveCount(1);
  const summary = notice(page).locator("summary");
  await expect(notice(page).locator(".condition-caption")).toHaveText(
    "未套用：英文、PDF、偏好測站資料、JSON",
  );
  await expect(
    latest(page).locator(".condition-chip > [aria-hidden]"),
  ).toHaveText(["2020～2025 年", "CSV"]);
  await expect(notice(page).locator(".calendar-note").first()).toBeHidden();
  await summary.focus();
  await page.keyboard.press("Enter");
  await expect(notice(page).locator(".calendar-note")).toHaveText([
    "未套用的條件：英文。",
    /結果可能包含這些地區/,
    "未套用的條件：PDF、偏好測站資料、JSON。",
    /偏好沒有當成篩選條件/,
  ]);
  await expect(latest(page).getByText("至少列有 CSV")).toBeVisible();
  await latest(page)
    .getByRole("button", { name: "清除未套用提示：排除台北市、排除新北市" })
    .click();
  await expect(notice(page).locator(".calendar-note")).toHaveText([
    "未套用的條件：英文。",
    "未套用的條件：PDF、偏好測站資料、JSON。",
    /偏好沒有當成篩選條件/,
  ]);

  for (const locale of ["zh-TW", "en"]) {
    const width = locale === "en" ? 375 : 320;
    await page.setViewportSize({ width, height: 780 });
    await page.goto("/?lang=" + locale);
    await ask(page, "literal");
    const caption = notice(page).locator(".condition-caption");
    await expect(caption).toContainText("2042-11-29");
    await expect(caption).toHaveCSS("white-space", "normal");
    await expect(notice(page).locator("summary")).toBeVisible();
    expect(
      await caption.evaluate((node) => node.scrollWidth <= node.clientWidth),
    ).toBe(true);
    expect(
      await page.evaluate(() => document.documentElement.scrollWidth),
    ).toBe(width);
  }
});

test("wraps a quoted omission without cutting its operand at punctuation", async ({
  page,
}) => {
  const operation =
    "Add both .tar。待確認、.extra-long-suffix-for-field-notes-and-observations";
  await page.setViewportSize({ width: 320, height: 760 });
  await mockTurns(page, {
    quoted: {
      cards: [card("quoted", { time: "match" })],
      applied_conditions: applied("2020-01-01", "2025-12-31"),
      condition_counts: { match: 1, unknown: 0, outside: 0, not_checked: 0 },
      reply: {
        notices: [omitted(["「" + operation + "」"])],
      },
    },
  });
  await page.goto("/");
  await ask(page, "quoted");
  const caption = notice(page).locator(".condition-caption");
  await expect(caption).toBeVisible();
  await expect(caption).toHaveText(`未套用：「${operation}」`);
  expect(
    await caption.evaluate((node) => {
      const text = document.createRange();
      text.selectNodeContents(node);
      return (
        text.getClientRects().length > 1 && node.scrollWidth <= node.clientWidth
      );
    }),
  ).toBe(true);
});

test("mixed results are grouped, and the summary separates the filters", async ({
  page,
}) => {
  await mockTurns(page, {
    mixed: {
      applied_conditions: applied("2022-01-01", "2022-12-31", true),
      condition_counts: { match: 1, unknown: 2, outside: 0, not_checked: 0 },
      cards: [
        card("a1", { time: "match", formats: "match" }),
        // A declared PDF beside a resource whose format is unknown.
        card("b2", { time: "match", formats: "unknown" }, { formats: ["PDF"] }),
        card(
          "c3",
          { time: "unknown", formats: "match" },
          { coverage: "absent" },
        ),
      ],
    },
  });
  await page.goto("/");
  await ask(page, "mixed");
  await expect(answer(page)).not.toContainText("篩選條件方面");
  await expect(latest(page).locator(".applied-item")).toHaveText([
    "資料涵蓋與 2022 年重疊",
    "至少列有 CSV",
  ]);
  await expect(notice(page)).toHaveCount(0);
  await expect(latest(page).locator(".result-total")).toContainText(
    "1 筆確認符合",
  );
  const candidates = latest(page).getByText("查看 2 筆條件待確認的資料集");
  await expect(latest(page).locator(".result-card:visible")).toHaveCount(1);
  await candidates.click();
  // Each candidate keeps its original rank after expansion.
  await expect(latest(page).locator(".card-rank")).toHaveText([
    "01",
    "02",
    "03",
  ]);
  await expect(
    latest(page).locator(".result-card").getByRole("heading"),
  ).toHaveCount(3);
  const [confirmed, format, time] = await latest(page)
    .locator(".result-card")
    .all();
  await expect(confirmed.locator(".unknown")).toHaveCount(0);
  await expect(format.locator(".unknown p")).toBeHidden();
  await format.getByText("格式待確認", { exact: true }).click();
  await expect(format.locator(".unknown p")).toHaveText(
    "有檔案無法判定格式，不能確定是否至少列有 CSV。",
  );
  await expect(
    format.getByLabel("資料集資訊").locator(".dataset-chip"),
  ).toHaveText(["2020～2025 年", "地區待確認", "PDF"]);
  await time.getByText("時間待確認", { exact: true }).click();
  await expect(time.locator(".unknown p")).toHaveText(
    "資料沒有標示涵蓋時間，不能確定是否涵蓋 2022 年。",
  );
});

test("says plainly when nothing can be confirmed, and why", async ({
  page,
}) => {
  const unknown = { time: "unknown" as const };
  await mockTurns(page, {
    "2035": {
      applied_conditions: applied("2035-01-01", "2035-12-31"),
      condition_counts: { match: 0, unknown: 20, outside: 0, not_checked: 0 },
      relevant_count: 2,
      cards: [
        card("d1", unknown, { coverage: "absent" }),
        card("e2", unknown, { coverage: "absent" }),
      ],
    },
    // A confirmed candidate exists but was not shown.
    shown: {
      applied_conditions: applied(null, null, true),
      condition_counts: { match: 3, unknown: 17, outside: 0, not_checked: 0 },
      cards: [card("f1", { formats: "unknown" }, { formats: ["PDF"] })],
    },
  });
  await page.goto("/");
  await ask(page, "2035");
  await expect(notice(page).locator(".condition-caption")).toContainText(
    "沒有結果能確認符合條件",
  );
  await expect(reason(page)).toBeHidden();
  await notice(page).locator("summary").click();
  await expect(reason(page)).toBeVisible();
  await expect(reason(page)).toContainText(
    "比對的 20 筆資料都缺少足夠資訊。待確認：涵蓋 2035 年。原因：資料沒有標示涵蓋時間。",
  );
  await expect(latest(page).locator(".result-total")).toContainText(
    "0 筆確認符合，另有 2 筆條件待確認",
  );
  await expect(
    latest(page).getByText("查看 2 筆年份待確認的資料集"),
  ).toBeVisible();
  // The notice comes before the results it explains.
  const order = await latest(page)
    .locator(".condition-notice, .more-results")
    .evaluateAll((items) =>
      items.map((item) =>
        item.classList.contains("condition-notice")
          ? "condition-notice"
          : "more-results",
      ),
    );
  expect(order).toEqual(["condition-notice", "more-results"]);

  await ask(page, "shown");
  await expect(notice(page).locator(".condition-caption")).toContainText(
    "列出的資料仍待確認是否符合條件",
  );
  await notice(page).locator("summary").click();
  await expect(reason(page)).toContainText(
    "顯示的資料都缺少足夠資訊。待確認：至少列有 CSV",
  );
  await expect(reason(page)).not.toContainText("比對的");
});

test("unconfirmed filters name the requested place and language", async ({
  page,
}) => {
  const language = { mode: "any" as const, include: ["eng"], exclude: [] };
  const place = "county:63000";
  await mockTurns(page, {
    both: {
      applied_conditions: { ...applied(null, null), place, language },
      cards: [card("d1", { place: "unknown", language: "unknown" })],
    },
    language: {
      applied_conditions: { ...applied(null, null), language },
      cards: [card("d2", { language: "unknown" })],
    },
  });
  await page.goto("/?lang=en");
  for (const [query, label] of [
    ["both", "Taipei City, Language English"],
    ["language", "Language English"],
  ]) {
    await ask(page, query);
    await expect(page.locator(".results")).toHaveCount(
      query === "both" ? 1 : 2,
    );
    await notice(page).locator("summary").click();
    await expect(reason(page)).toContainText(`Needs confirmation: ${label}.`);
  }
});

test("unconfirmed cards below the relevance band stay in the counted disclosure", async ({
  page,
}) => {
  const unknown = { time: "unknown" as const, formats: "match" as const };
  await mockTurns(page, {
    none: {
      applied_conditions: applied("2035-01-01", "2035-12-31", true),
      condition_counts: { match: 0, unknown: 20, outside: 0, not_checked: 0 },
      relevant_count: 0,
      cards: [
        card("n1", unknown, { coverage: "absent" }),
        card("o2", unknown, { coverage: "absent" }),
        card("p3", unknown, { coverage: "absent" }),
        card("q4", unknown, { coverage: "absent" }),
      ],
    },
  });
  await page.goto("/");
  await ask(page, "none");
  await expect(latest(page).locator(".result-total")).toContainText(
    "0 筆確認符合，另有 4 筆與主題較不相關、條件也待確認",
  );
  await expect(notice(page)).toHaveCount(1);
  const ranks = latest(page).locator(".result-card:visible .card-rank");
  await expect(ranks).toHaveCount(0);
  await latest(page).getByText("查看 4 筆年份待確認的資料集").click();
  await expect(ranks).toHaveText(["01", "02", "03", "04"]);
  await expect(latest(page).locator(".weak-label:visible")).toHaveCount(4);
});

test("the year label counts visible groups and requires every year to be uncertain", async ({
  page,
}) => {
  const unknown = { time: "unknown" as const };
  const first = card("a", unknown, { coverage: "absent" });
  const second = card("b", unknown, { coverage: "absent" });
  const search = {
    applied_conditions: applied("2035-01-01", "2035-12-31"),
    condition_counts: { match: 0, unknown: 20, outside: 0, not_checked: 0 },
    relevant_count: 1,
  };
  await mockTurns(page, {
    years: { ...search, cards: [first, second, card("c", unknown)] },
    mixed: {
      ...search,
      applied_conditions: applied("2035-01-01", "2035-12-31", true),
      cards: [first, card("d", { time: "match", formats: "unknown" })],
    },
  });
  await page.goto("/?lang=en");
  await ask(page, "years");
  await latest(page)
    .getByRole("button", {
      name: "Show 3 datasets with no confirmed year",
    })
    .click();
  await expect(latest(page).locator(".result-card:visible")).toHaveCount(3);
  await ask(page, "mixed");
  await expect(
    latest(page).locator(".more-results-toggle"),
  ).toHaveAccessibleName(
    "Show 1 dataset with unconfirmed conditions and 1 less relevant dataset",
  );
});

test("unscored results are visible without weaker labels", async ({ page }) => {
  await mockTurns(page, {
    plain: {
      applied_conditions: applied(null, null),
      cards: [card("i1", {}), card("j2", {})],
    },
  });
  await page.goto("/");
  await ask(page, "plain");
  await expect(latest(page).locator(".result-count")).toHaveText("2");
  await expect(latest(page).locator(".more-results")).toHaveCount(0);
  await expect(latest(page).locator(".weak-label")).toHaveCount(0);
  await expect(answer(page).locator(".message-text")).toHaveCount(0);
  await expect(notice(page)).toHaveCount(0);
  await expect(latest(page).getByRole("heading", { level: 3 })).toHaveText([
    "資料集 i1↗",
    "資料集 j2↗",
  ]);
});

test("a plain search under load displays the notice and groups nothing", async ({
  page,
}) => {
  const kept = {
    topic: "河川水質",
    time: { start: "2022-01-01", end: "2022-12-31" },
    formats: { mode: "any" as const, include: ["CSV"], exclude: [] },
  };
  await mockTurns(page, {
    filtered: {
      reply: { state: kept },
      applied_conditions: applied("2022-01-01", "2022-12-31", true),
      condition_counts: { match: 0, unknown: 1, outside: 0, not_checked: 0 },
      cards: [
        card(
          "k1",
          { time: "unknown", formats: "match" },
          { coverage: "absent" },
        ),
      ],
    },
    // The API checked no condition: every card is not_checked.
    busy: {
      reply: {
        status: "degraded",
        message: {
          text: "這則訊息中的條件未套用。請使用條件列。",
        },
        state: { topic: "busy", time: null, formats: null },
        changes: {
          added: { time: null, formats: null },
          removed: { time: kept.time, formats: kept.formats },
          kept: { time: null, formats: null },
        },
      },
      applied_conditions: null,
      condition_counts: { match: 0, unknown: 0, outside: 0, not_checked: 2 },
      cards: [
        card("l1", {}, { coverage: "absent" }),
        card("m2", {}, { formats: ["PDF"] }),
      ],
    },
  });
  await page.goto("/");
  await ask(page, "filtered");
  await expect(notice(page)).toHaveCount(1);
  await expect(latest(page).locator(".more-results")).toHaveCount(1);

  await ask(page, "busy");
  await expect(latest(page).locator(".turn-notice")).toHaveText(
    "這則訊息中的條件未套用。請使用條件列。",
  );
  await expect(latest(page).locator(".condition-changes")).toHaveText(
    "移除：2022 年、CSV。",
  );
  await expect(latest(page).locator(".applied-item")).toHaveCount(0);
  await expect(latest(page).locator(".more-results")).toHaveCount(0);
  await expect(latest(page).locator(".unknown")).toHaveCount(0);
  await expect(latest(page).getByRole("heading", { level: 3 })).toHaveText([
    "資料集 l1↗",
    "資料集 m2↗",
  ]);
});

test("whole years and months read as such, other days stay exact", async ({
  page,
}) => {
  const cases: [string | null, string | null, string][] = [
    ["2035-01-01", "2035-12-31", "資料涵蓋與 2035 年重疊"],
    ["2020-01-01", "2025-12-31", "資料涵蓋與 2020～2025 年重疊"],
    ["2024-02-01", "2024-02-29", "資料涵蓋與 2024 年 2 月重疊"],
    ["2024-03-01", "2024-05-31", "資料涵蓋與 2024 年 3 月～2024 年 5 月重疊"],
    ["2024-01-01", null, "資料涵蓋與 2024 年起的期間重疊"],
    [null, "2024-06-30", "資料涵蓋與 截至 2024 年 6 月的期間重疊"],
    [
      "2024-03-02",
      "2024-03-31",
      "資料涵蓋與 2024 年 3 月 2 日～2024 年 3 月 31 日重疊",
    ],
    [
      "2023-02-01",
      "2023-02-27",
      "資料涵蓋與 2023 年 2 月 1 日～2023 年 2 月 27 日重疊",
    ],
  ];
  await mockTurns(
    page,
    Object.fromEntries(
      cases.map(([start, end]) => [
        `${start} ${end}`,
        { applied_conditions: applied(start, end), cards: [] },
      ]),
    ),
  );
  await page.goto("/");
  for (const [start, end, label] of cases) {
    await ask(page, `${start} ${end}`);
    await expect(answer(page).locator(".message-text")).toHaveText(
      "這組條件沒有找到資料。可以放寬條件再試。",
    );
    await expect(latest(page).locator(".applied-item")).toHaveText([label]);
  }
});

test("shows the applied area and the location gap on unconfirmed results", async ({
  page,
}) => {
  await mockTurns(page, {
    area: {
      applied_conditions: { ...applied(null, null), place: "region:北部" },
      cards: [
        card("inside", { place: "match" }),
        card("unknown-location", { place: "unknown" }),
      ],
      reply: {
        state: {
          topic: "潮汐",
          place: "region:北部",
          time: null,
          formats: null,
        },
      },
    },
  });
  await page.goto("/");
  await ask(page, "area");
  await expect(
    latest(page).locator(".applied-item").getByText("北部"),
  ).toBeVisible();
  const unknown = latest(page)
    .locator(".result-card")
    .filter({ hasText: "unknown-location" });
  await expect(unknown).toBeHidden();
  await latest(page).locator(".more-results-toggle").click();
  await expect(unknown).toBeVisible();
  await unknown.getByLabel("資料涵蓋地區：地區待確認").click();
  await expect(unknown.getByText("資料沒有標示可確認的地區。")).toBeVisible();
});

function omitted(values: string[]): TurnResult["message"] {
  return {
    code: "conditions_omitted",
    params: { labels: values.map((value) => ({ kind: "literal", value })) },
  };
}
