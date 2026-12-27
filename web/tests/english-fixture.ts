import type { Locator, Page, Route } from "@playwright/test";
import { expect } from "@playwright/test";

import type {
  Card,
  ConditionEditor,
  Reply,
  SearchConditions,
  TurnResult,
} from "../src/api/endpoints";
import type {
  PublicOverviewReply,
  PublicSession,
} from "../src/generated/public-types";
import { privateAccess } from "./access-fixture";
import { submitWithEnter } from "./ask";
import {
  interactions,
  proofs,
  sendAccess,
  sendOverview,
  sendSession,
  sendTurn,
} from "./fixture-replies";

const datasetTitle = "河川水質監測紀錄";
export const switchToChinese = "Switch to Chinese, 中文";
export const longPublishers = Array.from(
  { length: 5 },
  (_, index) => String(index + 1) + "研".repeat(287) + (index === 4 ? '"' : ""),
);
const cjk =
  /[\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}\p{Script=Hangul}\p{Script=Bopomofo}\u3000-\u303f\uff00-\uffef]/u;

export async function expectEnglish(page: Page, state: string) {
  await expect(page.locator("html")).toHaveAttribute("lang", "en");
  const toggle = page.getByRole("button", {
    name: switchToChinese,
    exact: true,
  });
  await expect(toggle).toBeVisible();
  await expect(toggle).toHaveText("中文");
  await expect(toggle.locator("span")).toHaveAttribute("lang", "zh-Hant-TW");
  const strings = await toggle.evaluate(() => {
    const fields = [
      "aria-label",
      "aria-description",
      "aria-valuetext",
      "title",
      "placeholder",
      "alt",
    ];
    return [
      document.title,
      document.body.innerText,
      ...Array.from(document.body.querySelectorAll("*")).flatMap((element) => {
        if (
          !element.getClientRects().length ||
          !element.checkVisibility({ visibilityProperty: true })
        )
          return [];
        const attributes = fields.map(
          (name) => element.getAttribute(name) ?? "",
        );
        if (
          element instanceof HTMLInputElement ||
          element instanceof HTMLTextAreaElement
        )
          attributes.push(element.value);
        for (const pseudo of ["::before", "::after"])
          attributes.push(getComputedStyle(element, pseudo).content);
        return attributes;
      }),
    ];
  });
  strings.push(await page.locator("body").ariaSnapshot());
  // Help shows the Chinese name beside two English spellings.
  const chineseText = [datasetTitle, ...longPublishers, "淡水區"];
  const catalogData = chineseText.flatMap((value) => [
    value,
    JSON.stringify(value).slice(1, -1),
  ]);
  const cjkMatches = strings
    .map((value) =>
      catalogData.reduce(
        (text, data) => text.replaceAll(data, ""),
        value
          .replaceAll(switchToChinese, "")
          .replace(/(?<=^|\s)中文(?=\s|$)/gu, ""),
      ),
    )
    .flatMap((value) => value.split("\n").filter((line) => cjk.test(line)));
  expect(cjkMatches, `CJK in the ${state} English fixture`).toEqual([]);
}

export function englishScreenshots(page: Page, device: string, scheme: string) {
  return async (state: string, frame?: Locator) => {
    await expectEnglish(page, state);
    expect(
      await page.evaluate(() => document.documentElement.scrollWidth),
      `Horizontal overflow in ${state} on ${device}`,
    ).toBe(page.viewportSize()!.width);
    const overlappingHeaderControls = await page.evaluate(() => {
      const controls = Array.from(
        document.querySelectorAll(
          ".site-header .wordmark, .header-actions > a, .header-actions > button, .trace-choice > summary",
        ),
      )
        .map((item) => item.getBoundingClientRect())
        .filter((rect) => rect.width && rect.height);
      return controls.some((a, index) =>
        controls
          .slice(index + 1)
          .some(
            (b) =>
              Math.min(a.right, b.right) > Math.max(a.left, b.left) &&
              Math.min(a.bottom, b.bottom) > Math.max(a.top, b.top),
          ),
      );
    });
    expect(
      overlappingHeaderControls,
      `Overlapping header controls in ${state} on ${device}`,
    ).toBe(false);
    const options = {
      path: `test-results/ui-preview/en-${device}-${scheme}-${state}.png`,
      animations: "disabled" as const,
    };
    if (frame) await frame.screenshot(options);
    else await page.screenshot({ ...options, fullPage: true });
  };
}

export const advance = (page: Page) =>
  page.getByRole("textbox", { name: "Search or ask a follow-up" });

export async function search(page: Page, query = "Find river monitoring data") {
  await advance(page).fill(query);
  await submitWithEnter(page);
}

export async function fixture(
  page: Page,
  respond: (route: Route) => Promise<void>,
) {
  await page.route("**/api/access", (route) =>
    sendAccess(route, {
      ...privateAccess,
      trace_policy: {
        available: true,
        consent_version: "search-trace-v3",
        consent_versions: ["search-trace-v3", "search-trace-v4"],
        retention_days: 3,
      },
    }),
  );
  await page.route("**/api/session", (route) =>
    route.request().method() === "GET"
      ? route.fulfill({ status: 204 })
      : sendSession(route, {
          token: "english-fixture",
          version: 0,
          expires_in: 1800,
          max_turns: 20,
        } satisfies PublicSession),
  );
  const text =
    "The datasets track water quality and publish station observations.";
  await page.route("**/api/overview", (route) =>
    sendOverview(route, {
      version: route.request().postDataJSON().version,
      overview: {
        status: "ok",
        sentences: [{ text, sources: [1] }],
      },
    } satisfies PublicOverviewReply),
  );
  await page.route("**/api/interactions", interactions(page));
  await page.route("**/api/turn", respond);
}

export const conditions: SearchConditions = {
  time: {
    start: "2020-01-01",
    end: "2025-12-31",
    field: "data_coverage",
    relation: "overlaps",
    endpoints: "inclusive",
  },
  place: null,
  formats: { mode: "any", include: ["CSV"], exclude: [] },
};

const tools: ConditionEditor = {
  ids: {},
  formats: ["CSV", "PDF", "JSON"],
  max_formats: 3,
  max_catalog_values: 4,
  min_year: 1990,
  max_year: 2099,
};

export function sampleCards(count: number): Card[] {
  return Array.from({ length: count }, (_, index) => ({
    dataset_id: `water-${index}`,
    title: index === 0 ? datasetTitle : `Water quality station ${index + 1}`,
    url: `https://example.test/dataset/water-${index}`,
    organization_title: "River Monitoring Center",
    licence: index % 2 ? null : { id: "cc-by" },
    file_count: index + 1,
    snippet:
      index === 0
        ? "Overview of river monitoring station observations, with repeated measurements and notes about sample collection. Researchers can compare public records by their station locations and dates, and download the original observations as a CSV file."
        : "Public observations from a river monitoring station.",
    resource_formats: ["CSV", "PDF"],
    temporal_coverage: {
      start: "2020-01-01",
      end: "2025-12-31",
      status: "complete",
      source: "title",
    },
    condition_status: "match",
    condition_parts: { time: "match", formats: "match" },
    language: index === 0 ? undefined : ["eng"],
    inferred_language: index === 0 ? "zho" : undefined,
    resource_context: [],
    presentation:
      index === 0
        ? {
            summary: {
              source: "remarks",
              text: "Includes station coordinates and dates.",
            },
            missing_links: ["observations-2024.csv", ""],
          }
        : undefined,
  }));
}

type Search = NonNullable<TurnResult["search"]>;

export function results(options: Partial<Search> = {}): TurnResult {
  const applied =
    options.applied_conditions === undefined
      ? conditions
      : options.applied_conditions;
  return {
    status: "ok",
    message: { text: "" },
    state: {
      topic: "River water quality",
      time: applied?.time
        ? { start: applied.time.start, end: applied.time.end }
        : null,
      formats: applied?.formats ?? null,
      ...(applied?.place && { place: applied.place }),
      ...(applied?.publisher && { publisher: applied.publisher }),
      ...(applied?.data_type && { data_type: applied.data_type }),
      ...(applied?.language && { language: applied.language }),
    },
    timing_ms: { total: 723 },
    search: {
      cards: sampleCards(5),
      warnings: [],
      relevant_count: 2,
      applied_conditions: applied,
      ...options,
    },
  };
}

export function turnBody(
  version: number,
  result = results(),
  overrides: Partial<ConditionEditor> = {},
): Reply {
  const applied = result.search?.applied_conditions;
  const body: Reply = {
    version: version + 1,
    context_used: {
      reference_date: "2026-10-14",
      reference_time: "2026-10-14T08:00:00+08:00",
      timezone: "Asia/Taipei",
    },
    result,
    condition_editor: {
      ...tools,
      ids: {
        ...(applied?.time && { time: "a".repeat(64) }),
        ...(applied?.formats?.include.length && {
          formats_include: "b".repeat(64),
        }),
        ...(applied?.formats?.exclude.length && {
          formats_exclude: "c".repeat(64),
        }),
        ...(applied?.place && { place: "d".repeat(64) }),
        ...(applied?.publisher && { publisher_include: "e".repeat(64) }),
        ...(applied?.data_type && { data_type_include: "f".repeat(64) }),
        ...(applied?.language && { language_include: "1".repeat(64) }),
      },
      ...overrides,
    },
    interaction: proofs(result.search?.cards.length ?? 0),
  };
  return body;
}

export async function reply(
  route: Route,
  result = results(),
  overrides: Partial<ConditionEditor> = {},
  headers?: Record<string, string>,
) {
  const { version } = route.request().postDataJSON();
  await sendTurn(route, turnBody(version, result, overrides), headers);
}

export function response(
  status: TurnResult["status"],
  message: string,
): TurnResult {
  return {
    status,
    message: { text: message },
    state: { topic: "", time: null, formats: null },
    timing_ms: {},
    search: null,
  };
}
