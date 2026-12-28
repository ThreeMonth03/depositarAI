import { readFile } from "node:fs/promises";

import AxeBuilder from "@axe-core/playwright";
import type { Locator, Page, Response, Route } from "@playwright/test";
import { expect, test } from "@playwright/test";

import type { Overview, Reply } from "../src/api/endpoints";
import { citationStart } from "../src/graphemes";
import { activeAlert, privateAccess } from "./access-fixture";
import { composerReady, newSearch, searchEnded } from "./ask";

const viewports = {
  desktop: { width: 1440, height: 900 },
  mobile: { width: 390, height: 844 },
};
const schemes = ["light", "dark"] as const;
const title = "臺灣颱風路徑觀測資料";
const detailsQuery = "颱風路徑 2020–2025 CSV 英文";
const descriptionQuery = "颱風路徑觀測紀錄";
const descriptionTitle = "颱風路徑逐時觀測紀錄";
const longDescription = [
  "這套資料彙整歷年颱風中心的逐時位置、移動方向與強度變化。每筆觀測包含時間、經緯度及觀測方式，並保留原始紀錄中的缺值註記。",
  "研究者可依颱風名稱和觀測日期比對不同年份的路徑，或沿著同一條路徑檢查強度變化。資料也收錄登陸前後的觀測紀錄，便於分析移動速度。",
  "各年度資料附有欄位說明及觀測方法，並記載資料整理時採用的時間基準。跨年度比較時，請參考觀測方法和時間間隔的差異，再決定是否合併各批資料。",
  "檔案另附範例，說明如何讀取缺值與品質註記。",
].join("");
const citationSentences = [
  {
    text: "逐時觀測紀錄彙整颱風中心的位置與強度變化，可依颱風名稱和觀測日期比對不同年份的路徑，也能查看登陸前後的移動方向及速度，並比較不同觀測方法記錄的位置差異。",
    sources: [1, 2],
  },
  { text: "各年度均附欄位說明。", sources: [2] },
];
const output = "test-results/ui-preview";
const textbox = (page: Page) =>
  page.getByRole("textbox", { name: "搜尋或追問" });
const overview = (page: Page) => page.getByRole("region", { name: "AI 摘要" });
const explore = (page: Page) =>
  page.getByRole("contentinfo").getByRole("link", {
    name: "探索 depositar（另開新視窗）",
    exact: true,
  });
const brandLink = (scope: Page | Locator) =>
  scope.getByRole("link", { name: "depositar AI 首頁", exact: true });

async function syntheticResults(route: Route, query: string) {
  const response = await route.fetch();
  const reply: Reply = await response.json();
  const [paths, archive] = reply.result.search!.cards;
  paths.title = title;
  paths.organization_title = "氣象觀測研究中心";
  paths.snippet =
    "彙整颱風中心位置、移動方向與強度。可依測報時間比對路徑變化。";
  archive.title = "歷史颱風軌跡彙編";
  archive.organization_title = "臺灣氣候資料研究組";
  archive.snippet =
    "歷年颱風的觀測日期、路徑與登陸地點，附資料來源與欄位說明。";
  reply.result.timing_ms.total = 860;
  if (query === descriptionQuery) {
    for (const card of reply.result.search!.cards)
      card.snippet = longDescription;
    paths.title = descriptionTitle;
  }
  if (query === detailsQuery) {
    const time = { start: "2020-01-01", end: "2025-12-31" };
    const formats = { mode: "any" as const, include: ["CSV"], exclude: [] };
    reply.result.state = { ...reply.result.state, time, formats };
    reply.result.search!.applied_conditions = {
      time: {
        ...time,
        field: "data_coverage",
        relation: "overlaps",
        endpoints: "inclusive",
      },
      formats,
      place: null,
    };
    for (const card of reply.result.search!.cards) {
      card.condition_status = "match";
      card.condition_parts = { time: "match", formats: "match" };
    }
    reply.condition_editor!.ids.formats_include = "f".repeat(64);
    reply.result.notices = [
      {
        code: "conditions_omitted",
        params: { labels: [{ kind: "literal", value: "語言" }] },
      },
      { code: "preference_unapplied", params: {} },
    ];
  }
  const headers = response.headers();
  delete headers["content-length"];
  await route.fulfill({ response, headers, json: reply });
}

async function previewFixture(
  page: Page,
  { hold }: { hold?: Promise<void> } = {},
) {
  await page.route("**/api/access", (route) =>
    route.fulfill({ json: privateAccess }),
  );
  await page.route("**/api/turn", async (route) => {
    const { query } = route.request().postDataJSON();
    if (query === "找空氣品質資料") {
      await route.fulfill({
        status: 503,
        json: { error: { code: "public_entry_maintenance" } },
      });
    } else if (["颱風路徑", detailsQuery, descriptionQuery].includes(query)) {
      await hold;
      await syntheticResults(route, query);
    } else {
      await route.continue();
    }
  });
}

async function citationFixture(page: Page, sentences = citationSentences) {
  // The server's line is shared with the other tests and can be full.
  await page.route("**/api/overview", async (route) => {
    const { version } = route.request().postDataJSON();
    const summary: Overview = { status: "ok", sentences };
    await route.fulfill({ json: { version, overview: summary } });
  });
}

test("a citation takes the last grapheme and trailing punctuation", () => {
  for (const end of ["𠮷", "禰\u{E0100}", "e\u0301", "🇹🇼", "👩‍🔬"]) {
    const text = "資料" + end + "。」";
    expect(text.slice(citationStart(text))).toBe(end + "。」");
  }
  expect(citationStart("")).toBe(0);
  expect(citationStart("…")).toBe(0);
});

test("a citation can wrap on a narrow screen without Intl.Segmenter", async ({
  page,
}) => {
  await page.setViewportSize({ width: 320, height: 780 });
  await page.addInitScript(() => {
    Object.defineProperty(Intl, "Segmenter", { value: undefined });
  });
  await previewFixture(page);
  const text = "觀測資料".repeat(20) + "𠮷";
  await citationFixture(page, [{ text, sources: [1] }]);
  await page.goto("/");
  await search(page, "颱風路徑");
  const summary = overview(page).locator(".overview-text");
  await expect(summary.locator(".overview-citation-tail")).toHaveText("𠮷1");
  expect(await summary.evaluate((p) => p.scrollWidth <= p.clientWidth)).toBe(
    true,
  );
});

test("the citation stays with the whole last character and punctuation", async ({
  page,
}) => {
  const ending = "👩‍🔬。」";
  await previewFixture(page);
  await citationFixture(page, [{ text: "觀測員" + ending, sources: [1] }]);
  await page.goto("/");
  await search(page, "颱風路徑");
  const tail = overview(page).locator(".overview-citation-tail");
  await expect(tail).toHaveText(ending + "1");
});

async function search(page: Page, query: string) {
  await textbox(page).fill(query);
  await page.getByRole("button", { name: "送出搜尋" }).click();
}

async function capture(page: Page, prefix: string, state: string) {
  await page.evaluate(async () => {
    await document.fonts.ready;
    window.scrollTo(0, 0);
  });
  await page.screenshot({
    path: `${output}/${prefix}-${state}.png`,
    fullPage: true,
    animations: "disabled",
  });
}

async function captureBrandHeader(page: Page, prefix: string, state: string) {
  await page.getByRole("banner").screenshot({
    path: `${output}/${prefix}-${state}-header.png`,
    animations: "disabled",
  });
}

for (const [device, viewport] of Object.entries(viewports)) {
  test(`first-impression results have matching description labels on ${device}`, async ({
    page,
    baseURL,
  }) => {
    await page.setViewportSize(viewport);
    const external: string[] = [];
    await page.route(
      (url) => url.origin !== new URL(baseURL!).origin,
      (route) => {
        external.push(route.request().url());
        return route.abort();
      },
    );
    await previewFixture(page);
    await page.goto("/");
    await search(page, descriptionQuery);
    await expect(page.locator(".result-total")).toContainText("2 筆較相關");
    await page
      .getByRole("button", { name: "查看其他 3 筆可能相關的結果" })
      .click();
    const toggles = page.getByRole("button", { name: /^展開描述：/ });
    await expect(toggles).toHaveCount(5);
    await toggles.first().press("Enter");
    await expect(
      page.getByRole("button", { name: `收合描述：${descriptionTitle}` }),
    ).toBeFocused();
    const axe = await new AxeBuilder({ page })
      .include(".results")
      .withRules(["label-content-name-mismatch"])
      .analyze();
    expect(axe.violations).toEqual([]);
    expect(
      axe.passes.find(({ id }) => id === "label-content-name-mismatch")?.nodes
        .length,
    ).toBeGreaterThanOrEqual(5);
    expect(external).toEqual([]);
    await capture(page, `ux735-${device}`, "candidate-descriptions");
  });

  test(`a follow-up scrolls into view and can stop waiting on ${device}`, async ({
    page,
  }) => {
    await page.setViewportSize(viewport);
    await page.clock.install();
    await page.goto("/");
    await search(page, "颱風路徑");
    await page
      .getByRole("button", { name: "查看其他 3 筆可能相關的結果" })
      .click();
    const followUp = "改找水庫水位 CSV 資料";
    let release = () => {};
    const hold = new Promise<void>((resolve) => {
      release = resolve;
    });
    const sent = page.waitForRequest("**/api/turn");
    const aborted = page.waitForEvent("requestfailed", {
      predicate: (request) => request.url().endsWith("/api/turn"),
    });
    await page.route("**/api/turn", async (route) => {
      await hold;
      await route.abort().catch(() => {});
    });
    try {
      await composerReady(page);
      await textbox(page).fill(followUp);
      await page.evaluate(() => window.scrollTo(0, 0));
      await textbox(page).press("Enter");
      expect((await sent).postDataJSON().query).toBe(followUp);
      const progress = page.locator(".search-progress");
      await expect(page.getByText(followUp, { exact: true })).toBeInViewport({
        ratio: 1,
      });
      await expect(progress).toBeInViewport({ ratio: 1 });
      await page.clock.fastForward(11_000);
      await expect(progress).toContainText(/已等候 (1[1-9]|[2-9]\d|\d{3,}) 秒/);
      await expect(progress).not.toContainText(/排隊|依序處理/);
      await page.screenshot({
        path: `${output}/ux735-${device}-follow-up-wait.png`,
        animations: "disabled",
      });
      await progress.getByRole("button", { name: "停止等待" }).press("Enter");
      await expect(progress).toHaveCount(0);
      await expect(textbox(page)).toHaveValue(followUp);
      expect((await aborted).failure()?.errorText).toContain("ABORTED");
    } finally {
      release();
    }
    await page.unroute("**/api/turn");
    const restart = page.getByRole("button", {
      name: "開始新搜尋並保留問題",
      exact: true,
    });
    await expect(restart).toBeFocused();
    await restart.press("Enter");
    await expect(textbox(page)).toBeFocused();
    await expect(textbox(page)).toHaveValue(followUp);
    const newTurn = page.waitForRequest("**/api/turn");
    await textbox(page).press("Enter");
    expect((await newTurn).postDataJSON()).toMatchObject({
      query: followUp,
      version: 0,
    });
    await searchEnded(page, 1);
  });

  test(`examples can be reviewed before submitting on ${device}`, async ({
    page,
  }) => {
    await page.setViewportSize(viewport);
    await page.goto("/");
    const requests: string[] = [];
    page.on("request", (request) => {
      const path = new URL(request.url()).pathname;
      if (path === "/api/session" || path === "/api/turn") requests.push(path);
    });
    await page.getByRole("button", { name: /^颱風路徑/ }).click();
    await expect(textbox(page)).toBeFocused();
    await expect(textbox(page)).toHaveValue("颱風路徑");
    await page
      .getByRole("button", { name: /^2024 年臺北市的河川水質/ })
      .press("Enter");
    await expect(textbox(page)).toHaveValue(
      "2024 年臺北市的河川水質，只要 CSV",
    );
    expect(requests).toEqual([]);
    await capture(page, `ux735-${device}`, "example-draft");
  });
}

async function verifyBrand(brand: Locator) {
  const ai = brand.getByText("AI", { exact: true });
  await expect(ai).toBeVisible();
  const { color, accent, tracking, weight } = await ai.evaluate((element) => {
    const swatch = document.createElement("span");
    swatch.style.color = "var(--accent)";
    element.append(swatch);
    const style = getComputedStyle(element);
    const appearance = {
      color: style.color,
      accent: getComputedStyle(swatch).color,
      tracking: parseFloat(style.letterSpacing) / parseFloat(style.fontSize),
      weight: style.fontWeight,
    };
    swatch.remove();
    return appearance;
  });
  expect(color).toBe(accent);
  expect(tracking).toBeCloseTo(-0.065, 3);
  expect(weight).toBe("700");
}

async function verifyLayout(page: Page, width: number) {
  const measured = await page.evaluate(
    () => document.documentElement.scrollWidth,
  );
  expect(
    measured,
    "page width including horizontal overflow",
  ).toBeLessThanOrEqual(width);
  await verifyColorContrast(page);
}

async function verifyColorContrast(page: Page) {
  const { violations, passes } = await new AxeBuilder({ page })
    .withRules(["color-contrast"])
    .analyze();
  expect(
    violations.map(({ nodes }) =>
      nodes.map(({ target, failureSummary }) => ({
        target,
        failureSummary,
      })),
    ),
  ).toEqual([]);
  expect(passes.map(({ id }) => id)).toContain("color-contrast");
}

function luminance(color: string) {
  const [red, green, blue] = color.match(/\d+/g)!.map((channel) => {
    const srgb = Number(channel) / 255;
    return srgb <= 0.04045 ? srgb / 12.92 : ((srgb + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * red + 0.7152 * green + 0.0722 * blue;
}

function contrast(first: string, second: string) {
  const a = luminance(first);
  const b = luminance(second);
  return (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
}

async function verifyDescriptionContrast(button: Locator, background: string) {
  const { color, outlineColor } = await button.evaluate((element) => {
    const style = getComputedStyle(element);
    return { color: style.color, outlineColor: style.outlineColor };
  });
  expect(
    contrast(color, background),
    "button text contrast",
  ).toBeGreaterThanOrEqual(4.5);
  expect(
    contrast(outlineColor, background),
    "focus outline contrast",
  ).toBeGreaterThanOrEqual(3);
}

async function verifyCitationLines(page: Page) {
  const panel = overview(page);
  await expect(panel.getByRole("link")).toHaveText(["1", "2", "2"]);
  for (const { text } of citationSentences)
    await expect(panel).toContainText(text);
  const orphaned = await panel
    .locator(".overview-text")
    .evaluate(async (text) => {
      await document.fonts.ready;
      const groups = [...text.querySelectorAll(".overview-citations")];
      const { width } = text.getBoundingClientRect();
      const lineHeight = parseFloat(getComputedStyle(text).lineHeight);
      const misses: { width: number; citation: string | null }[] = [];
      // Exercise nearby wrap points across fonts while keeping the viewport fixed.
      try {
        for (let inset = 0; inset <= 64; inset += 4) {
          text.style.maxWidth = `${width - inset}px`;
          for (const group of groups) {
            const ending = group.previousSibling!;
            const range = document.createRange();
            range.setStart(ending, ending.textContent!.length - 2);
            range.setEndAfter(ending);
            const badge = group.getBoundingClientRect();
            const center = (rect: DOMRect) => rect.top + rect.height / 2;
            const sameLine = [...range.getClientRects()].every(
              (glyph) =>
                Math.abs(center(glyph) - center(badge)) < lineHeight / 2,
            );
            if (!sameLine) {
              misses.push({
                width: width - inset,
                citation: group.textContent,
              });
            }
          }
        }
      } finally {
        text.style.removeProperty("max-width");
      }
      return misses;
    });
  expect(
    orphaned,
    "citation badges stay on the line with the sentence ending",
  ).toEqual([]);
}

async function verifyGlowContrast(page: Page) {
  await expect(page.locator("body")).toHaveCSS(
    "background-image",
    /^radial-gradient\(/,
  );
  // Axe may need a solid background to assess text placed over a gradient.
  for (const background of ["--home-glow", "--canvas"]) {
    const style = await page.addStyleTag({
      content: `body:has(.home) {
        background-image: none;
        background-color: var(${background});
      }`,
    });
    try {
      await verifyColorContrast(page);
    } finally {
      await style.evaluate((element) =>
        element.parentNode?.removeChild(element),
      );
    }
  }
}

async function verifyHomeBrand(page: Page, height: number) {
  const heading = page.getByRole("heading", { name: "depositar AI" });
  await verifyBrand(heading);
  const subtitle = page.getByText("用一句話搜尋 depositar 的研究資料");
  await expect(subtitle).toBeVisible();
  await expect(brandLink(page.getByRole("banner"))).toBeVisible();
  const logo = heading.locator("img");
  await expect(logo).toBeVisible();
  await expect
    .poll(() => logo.evaluate((image: HTMLImageElement) => image.naturalWidth))
    .toBeGreaterThan(0);
  const dimensions = await logo.evaluate((element: HTMLImageElement) => ({
    width: element.width,
    height: element.height,
  }));
  expect(dimensions.width).toBeGreaterThanOrEqual(56);
  expect(dimensions.width).toBeLessThanOrEqual(72);
  expect(dimensions.width).toBe(dimensions.height);
  const { fontSize, lines } = await subtitle.evaluate((element) => {
    const range = document.createRange();
    range.selectNodeContents(element);
    const lineTops = new Set(
      Array.from(range.getClientRects(), (rect) => rect.top),
    );
    return {
      fontSize: parseFloat(getComputedStyle(element).fontSize),
      lines: lineTops.size,
    };
  });
  expect(fontSize).toBeGreaterThanOrEqual(16);
  expect(lines).toBe(1);
  const topics = page.getByRole("region", { name: "搜尋範例" });
  const top = (await heading.boundingBox())!.y;
  const bottom = (await topics.boundingBox())!;
  const center = (top + bottom.y + bottom.height) / 2 / height;
  expect(center).toBeGreaterThanOrEqual(0.35);
  expect(center).toBeLessThanOrEqual(0.4);
  await expect(explore(page)).toHaveAttribute(
    "href",
    "https://data.depositar.io",
  );
  const logoPath = await logo.evaluate(
    (image: HTMLImageElement) => image.currentSrc,
  );
  const dark = await page.evaluate(
    () => matchMedia("(prefers-color-scheme: dark)").matches,
  );
  expect(new URL(logoPath).pathname).toMatch(
    dark ? /search-symbol-dark-/ : /search-symbol-(?!dark-)/,
  );
  return logoPath;
}

async function verifyResultBrand(
  page: Page,
  logoPath: string,
  mobile: boolean,
) {
  const brand = brandLink(page.getByRole("banner"));
  if (!mobile) await verifyBrand(brand);
  const logo = brand.locator("img");
  await expect(logo).toBeVisible();
  await expect(logo).toHaveJSProperty("currentSrc", logoPath);
  const titleLink = page
    .getByRole("heading", { name: title })
    .getByRole("link");
  await expect(titleLink).toHaveCSS("text-decoration-line", "none");
  await expect(titleLink).toHaveCSS("font-weight", "700");
  const accent = await overview(page)
    .getByRole("heading")
    .evaluate((element) => getComputedStyle(element).color);
  await expect(titleLink).toHaveCSS("color", accent);
  await titleLink.hover();
  await expect(titleLink).toHaveCSS("text-decoration-line", "underline");
  await page.mouse.move(0, 0);
}

async function verifyHeader(page: Page, hasConversation = false) {
  const link = explore(page);
  const banner = page.getByRole("banner");
  const help = banner.getByRole("link", { name: "使用說明", exact: true });
  const reset = banner.getByRole("button", { name: "＋ 新搜尋", exact: true });
  await expect(page.getByRole("contentinfo")).toHaveCount(1);
  await expect(
    banner.getByRole("link", { name: /^探索 depositar/ }),
  ).toHaveCount(0);
  await expect(link).toHaveAttribute("target", "_blank");
  await expect(link).toHaveAttribute("rel", "noopener noreferrer");
  await expect(reset).toHaveCount(hasConversation ? 1 : 0);
  const language = banner.getByRole("button", { name: "English", exact: true });
  const controls = hasConversation ? [help, reset, language] : [help, language];
  await banner.evaluate((header) => header.scrollIntoView({ block: "start" }));
  const boxes = await Promise.all(
    controls.map(async (control) => {
      await expect(control).toBeInViewport({ ratio: 1 });
      return (await control.boundingBox())!;
    }),
  );
  for (const [index, box] of boxes.slice(1).entries()) {
    const previous = boxes[index];
    if (Math.abs(box.y - previous.y) < 1)
      expect(previous.x + previous.width).toBeLessThan(box.x);
    else expect(previous.y + previous.height).toBeLessThan(box.y);
  }
  if (hasConversation) {
    await expect(reset).toHaveCSS("font-weight", "650");
    await expect(reset).not.toHaveCSS("background-color", "rgba(0, 0, 0, 0)");
    const brand = (await banner.locator(".wordmark").boundingBox())!;
    for (const box of boxes) {
      const horizontalGap = box.x - brand.x - brand.width;
      const verticalGap = box.y - brand.y - brand.height;
      expect(Math.max(horizontalGap, verticalGap)).toBeGreaterThanOrEqual(4);
    }
  }
  await link.hover();
  await expect(link).toHaveCSS("text-decoration-line", "underline");
  await verifyColorContrast(page);
  await page.mouse.move(0, 0);
  await help.press("Shift+Tab");
  const brand = brandLink(banner);
  await expect(brand).toBeFocused();
  await expect(brand).toHaveCSS("outline-style", "solid");
  await expect(brand).toHaveCSS("outline-width", "2px");
}

async function captureHeaderPanel(page: Page, prefix: string, width: number) {
  await page.route("**/api/access", (route) =>
    route.fulfill({
      json: {
        ...privateAccess,
        trace_policy: {
          available: true,
          consent_version: "search-trace-v3",
          consent_versions: ["search-trace-v3", "search-trace-v4"],
          retention_days: 3,
        },
      },
    }),
  );
  await page.goto("/");
  const toggle = page.locator(".trace-choice > summary");
  const panel = page.locator(".header-panel");
  await toggle.press("Enter");
  await expect(panel.getByRole("checkbox")).toBeVisible();
  const ink = await page
    .locator("body")
    .evaluate((element) => getComputedStyle(element).color);
  await expect(toggle).toHaveCSS("color", ink);
  const accent = await toggle.evaluate((element) => {
    const swatch = document.createElement("span");
    swatch.style.color = "var(--accent)";
    element.append(swatch);
    const color = getComputedStyle(swatch).color;
    swatch.remove();
    return color;
  });
  await expect(toggle).toHaveCSS("border-top-color", accent);
  const language = page
    .getByRole("banner")
    .getByRole("button", { name: "English" });
  const box = (await language.boundingBox())!;
  await expect(toggle).toHaveCSS("height", `${box.height}px`);
  expect((await toggle.boundingBox())!.y).toBe(box.y);
  await expect(panel.locator("p").first()).toHaveCSS("color", ink);
  await verifyLayout(page, width);
  await toggle.blur();
  await capture(page, prefix, "header-panel");
}

async function expectUnmoved(
  target: Locator,
  before: Awaited<ReturnType<Locator["boundingBox"]>>,
) {
  const after = await target.boundingBox();
  expect(before).not.toBeNull();
  expect(after).not.toBeNull();
  for (const dimension of ["x", "y", "width", "height"] as const)
    expect(
      Math.abs(after![dimension] - before![dimension]),
    ).toBeLessThanOrEqual(1);
}

for (const [device, viewport] of Object.entries(viewports)) {
  for (const locale of ["zh-TW", "en"] as const) {
    test(`record notice keeps the composer and results steady on ${device} in ${locale}`, async ({
      page,
    }) => {
      await page.setViewportSize(viewport);
      await page.emulateMedia({ reducedMotion: "reduce" });
      await page.goto(`/?lang=${locale}`);
      const composer = page.getByRole("search");
      const trigger = page.locator(".trace-choice > summary");
      const disclosure = page.locator(".trace-choice");
      const consent = disclosure.getByRole("checkbox");
      await expect(trigger).toHaveAccessibleName(
        locale === "en" ? "Help improve search" : "協助改進搜尋",
      );
      const home = await composer.boundingBox();

      await trigger.press("Enter");
      await expect(disclosure).toHaveJSProperty("open", true);
      await expectUnmoved(composer, home);
      await page.keyboard.press("Tab");
      if (device === "mobile") {
        await expect(
          disclosure.getByRole("button", {
            name: locale === "en" ? "Close" : "關閉",
            exact: true,
          }),
        ).toBeFocused();
        await page.keyboard.press("Tab");
      }
      await expect(consent).toBeFocused();
      await page.keyboard.press("Escape");
      await expect(consent).toBeHidden();
      await expect(trigger).toBeFocused();
      await expectUnmoved(composer, home);

      await trigger.click();
      await page.mouse.click(2, viewport.height / 3);
      await expect(consent).toBeHidden();
      await expect(trigger).toBeFocused();
      await expectUnmoved(composer, home);

      await trigger.click();
      const box = composer.getByRole("textbox");
      await box.click();
      await expect(consent).toBeHidden();
      await expect(box).toBeFocused();

      await trigger.click();
      await page.locator("section.examples button").first().click();
      await expect(consent).toBeHidden();
      await expect(box).toBeFocused();
      // An example of two lines makes the box higher.
      await box.fill("");

      await trigger.click();
      await consent.check();
      await trigger.press("Enter");
      await expect(consent).toBeHidden();
      await expect(trigger).toBeFocused();
      await expectUnmoved(composer, home);

      await composer.getByRole("textbox").fill("颱風路徑");
      await composer.getByRole("textbox").press("Enter");
      const results = page.locator(".results").last();
      await expect(results).toBeVisible();
      await expect(page.locator(".overview-text")).toBeVisible();
      await page.evaluate(() => window.scrollTo(0, 0));
      const resultPosition = await results.boundingBox();
      const followUpPosition = await composer.boundingBox();
      await trigger.click();
      await expect(disclosure.locator(".trace-state")).toBeVisible();
      await expectUnmoved(composer, followUpPosition);
      await expectUnmoved(results, resultPosition);
      await trigger.click();
      await expect(disclosure.locator(".trace-state")).toBeHidden();
      await expectUnmoved(composer, followUpPosition);
      await expectUnmoved(results, resultPosition);
    });
  }
}

test("a search after an omitted condition and its retry request ten results", async ({
  page,
}) => {
  await page.setViewportSize(viewports.mobile);
  const turns: { query: string; top_k: number }[] = [];
  await page.route("**/api/turn", (route) => {
    const { query, top_k } = route.request().postDataJSON();
    turns.push({ query, top_k });
    return turns.length === 2
      ? route.fulfill({
          status: 503,
          json: { error: { code: "public_entry_maintenance" } },
        })
      : route.continue();
  });
  await page.goto("/");
  await expect(page.getByLabel("結果數")).toHaveCount(0);
  await search(page, "附近的海岸侵蝕資料");
  await expect(page.locator(".results .result-notices")).toContainText(
    "未套用的條件：附近",
  );
  await expect(page.locator(".results")).toHaveCount(1);

  await expect(page.getByLabel("結果數")).toHaveCount(0);
  await verifyLayout(page, viewports.mobile.width);
  await search(page, "颱風路徑");
  const alert = page.locator(".state-notice");
  await expect(alert).toContainText("搜尋服務暫時無法使用，請稍後再試。");
  expect(turns).toEqual([
    { query: "附近的海岸侵蝕資料", top_k: 10 },
    { query: "颱風路徑", top_k: 10 },
  ]);

  await alert.getByRole("button", { name: "重試這次搜尋" }).click();
  await expect(page.locator(".results")).toHaveCount(2);
  expect(turns).toHaveLength(3);
  expect(turns[2]).toEqual(turns[1]);
  await expect(page.getByLabel("結果數")).toHaveCount(0);
});

test("transient search failure can be retried into keyword results", async ({
  page,
}) => {
  let attempts = 0;
  await page.route("**/api/turn", async (route) => {
    if (++attempts === 1) {
      await route.fulfill({
        status: 503,
        json: { error: { code: "upstream_unavailable" } },
      });
      return;
    }
    const response = await route.fetch();
    const reply: Reply = await response.json();
    reply.result.search!.warnings.push("vector_recall_unavailable");
    await route.fulfill({ response, json: reply });
  });
  await page.goto("/");
  await search(page, "颱風路徑");
  const alert = page.locator(".state-notice");
  await expect(alert).toContainText("暫時無法完成搜尋");
  await alert.getByRole("button", { name: "重試這次搜尋" }).click();
  await expect(page.locator(".results")).toBeVisible();
  await expect(
    page.getByText("這次只比對了你輸入的詞，結果可能不完整。"),
  ).toBeVisible();
  expect(attempts).toBe(2);
});

test("a whitespace-only dataset title has a visible, named link", async ({
  page,
}) => {
  await page.route("**/api/turn", async (route) => {
    const response = await route.fetch();
    const reply: Reply = await response.json();
    reply.result.search!.cards[0].title = " \t\u3000 ";
    await route.fulfill({ response, json: reply });
  });
  await page.goto("/");
  await search(page, "颱風路徑");
  const card = page.locator(".result-card").first();
  await expect(card).toBeVisible();
  const { violations } = await new AxeBuilder({ page })
    .include(".results")
    .withRules(["link-name", "color-contrast"])
    .analyze();
  expect(violations.map(({ id }) => id)).toEqual([]);
  const link = card.getByRole("link", { name: "查看資料集", exact: true });
  await expect(link).toBeVisible();
  await expect(link).toContainText("查看資料集");
  await expect(link).toHaveAttribute(
    "href",
    /^https:\/\/data\.depositar\.io\/dataset\//,
  );
});

for (const [device, viewport] of Object.entries(viewports)) {
  for (const scheme of schemes) {
    test(`reconnecting search preview: ${device} ${scheme}`, async ({
      page,
    }) => {
      await page.setViewportSize(viewport);
      await page.emulateMedia({ colorScheme: scheme, reducedMotion: "reduce" });
      await previewFixture(page);
      await page.route(
        "**/api/turn",
        (route) => route.fulfill({ status: 502, body: "Bad Gateway" }),
        { times: 1 },
      );
      let resume = () => {};
      const hold = new Promise<void>((resolve) => {
        resume = resolve;
      });
      await page.route("**/api/session", async (route) => {
        if (route.request().method() === "GET") await hold;
        await route.continue();
      });
      await page.goto("/");
      await search(page, "颱風路徑");
      try {
        await expect(page.locator(".turn-announcement")).toContainText(
          "連線中斷，正在重新連線…",
        );
        await textbox(page).fill("只要 CSV");
        await expect(page.locator(".composer button")).toBeDisabled();
        await verifyLayout(page, viewport.width);
        await capture(page, `${device}-${scheme}`, "reconnecting");
      } finally {
        resume();
      }
      await expect(page.getByRole("heading", { name: title })).toBeVisible();
      await expect(textbox(page)).toHaveValue("只要 CSV");
    });

    test(`search UI preview and contrast: ${device} ${scheme}`, async ({
      page,
    }) => {
      await page.setViewportSize(viewport);
      await page.emulateMedia({ colorScheme: scheme, reducedMotion: "reduce" });
      let release = () => {};
      const hold = new Promise<void>((resolve) => {
        release = resolve;
      });
      await previewFixture(page, { hold });
      await page.goto("/");
      await composerReady(page);
      await expect(page.locator("html")).toHaveCSS("color-scheme", scheme);
      await expect(page.getByLabel("結果數")).toHaveCount(0);
      await expect(page.locator(".trace-choice")).toHaveCount(0);
      const logoPath = await verifyHomeBrand(page, viewport.height);
      await verifyHeader(page);
      const prefix = `${device}-${scheme}`;
      await verifyLayout(page, viewport.width);
      await verifyGlowContrast(page);
      await capture(page, prefix, "home");

      const help = page
        .getByRole("banner")
        .getByRole("link", { name: "使用說明", exact: true });
      await help.press("Enter");
      const chapters = page.getByRole("navigation", { name: "本頁主題" });
      await chapters.getByRole("link").last().press("Enter");
      await expect(page.locator("h2#catalog")).toBeVisible();
      await chapters.getByRole("link").first().press("Enter");
      await expect(page.locator("h2#usage")).toBeVisible();
      await verifyColorContrast(page);
      await page.getByRole("link", { name: "返回搜尋" }).press("Enter");
      const request = page.waitForRequest(
        (item) => item.url().endsWith("/api/turn") && item.method() === "POST",
      );
      await search(page, "颱風路徑");
      try {
        expect((await request).postDataJSON().top_k).toBe(10);
        await expect(page.locator(".search-progress")).toContainText(
          "等待時可以先寫下一個問題。",
        );
        await expect(page.locator(".turn-announcement")).toContainText(
          "正在處理你的搜尋",
        );
      } finally {
        release();
      }
      await expect(overview(page).getByRole("link")).toHaveText(["1", "2"]);
      await expect(page.getByRole("heading", { name: title })).toBeVisible();
      await expect(page.getByLabel("結果數")).toHaveCount(0);
      await verifyResultBrand(page, logoPath, device === "mobile");
      await verifyHeader(page, true);
      const results = page.locator(".results").last();
      await expect(
        results.getByRole("group", { name: "這次的搜尋條件" }),
      ).toHaveCount(0);
      await expect(
        results.getByText("關於這次結果", { exact: true }),
      ).toHaveCount(0);
      const download = results
        .locator(".result-note")
        .getByText("下載清單", { exact: false });
      await expect(download).toHaveCount(1);
      const countBox = (await results.locator(".result-count").boundingBox())!;
      const downloadBox = (await download.boundingBox())!;
      expect(countBox.x).toBeLessThan(downloadBox.x);
      expect(
        Math.abs(
          countBox.y +
            countBox.height / 2 -
            downloadBox.y -
            downloadBox.height / 2,
        ),
      ).toBeLessThan(6);
      const weak = results.getByRole("button", {
        name: "查看其他 3 筆可能相關的結果",
      });
      const weakBox = (await weak.boundingBox())!;
      const resultsBox = (await results.boundingBox())!;
      expect(weakBox.x + weakBox.width / 2).toBeCloseTo(
        resultsBox.x + resultsBox.width / 2,
        0,
      );
      await download.press("Enter");
      await expect(
        results.getByRole("button", { name: "下載清單 CSV" }),
      ).toBeVisible();
      await expect(
        results.getByRole("button", { name: "下載清單 JSON" }),
      ).toBeVisible();
      await verifyColorContrast(page);
      await download.press("Escape");
      await expect(download).toBeFocused();
      await expect(
        results.getByRole("button", { name: "下載清單 CSV" }),
      ).toBeHidden();
      await download.blur();
      await verifyLayout(page, viewport.width);
      await capture(page, prefix, "results");
      await captureBrandHeader(page, prefix, "results");

      await help.click();
      const helpHeader = page.getByRole("banner");
      const helpBrand = brandLink(helpHeader);
      if (device === "desktop") await verifyBrand(helpBrand);
      await expect(helpBrand.locator("img")).toHaveJSProperty(
        "currentSrc",
        logoPath,
      );
      const back = helpHeader.getByRole("link", { name: "返回搜尋" });
      await expect(back).toBeInViewport({ ratio: 1 });
      const brandBox = (await helpBrand.boundingBox())!;
      expect(brandBox.x + brandBox.width).toBeLessThan(
        (await back.boundingBox())!.x,
      );
      await captureBrandHeader(page, prefix, "help");
      await helpBrand.click();
      await expect(page.getByRole("heading", { name: title })).toBeVisible();
    });

    test(`search UI omission, reset and error: ${device} ${scheme}`, async ({
      page,
    }) => {
      await page.setViewportSize(viewport);
      await page.emulateMedia({ colorScheme: scheme, reducedMotion: "reduce" });
      await previewFixture(page);
      await page.goto("/");
      await search(page, "颱風路徑");
      await expect(page.getByRole("heading", { name: title })).toBeVisible();
      const prefix = `${device}-${scheme}`;

      await search(page, "只要附近的資料");
      await expect(
        page.locator(".results .result-notices").last(),
      ).toContainText("未套用的條件：附近");
      await verifyLayout(page, viewport.width);
      await capture(page, prefix, "condition-omission");

      const reset = newSearch(page);
      await reset.click();
      await expect(page.locator("button.reset")).toHaveCount(0);
      await expect(page.getByLabel("結果數")).toHaveCount(0);
      const nextRequest = page.waitForRequest(
        (item) => item.url().endsWith("/api/turn") && item.method() === "POST",
      );
      await search(page, "找空氣品質資料");
      expect((await nextRequest).postDataJSON().top_k).toBe(10);
      await expect(activeAlert(page)).toContainText(
        "搜尋服務暫時無法使用，請稍後再試。",
      );
      await expect(
        page.getByRole("button", { name: "重試這次搜尋" }),
      ).toBeEnabled();
      await verifyLayout(page, viewport.width);
      await capture(page, prefix, "error");
      await captureHeaderPanel(page, prefix, viewport.width);
    });

    test.describe(`help focus: ${device} ${scheme}`, () => {
      test.use({
        viewport,
        colorScheme: scheme,
        hasTouch: device === "mobile",
      });

      test("moves focus on pointer and keyboard navigation", async ({
        page,
      }) => {
        await page.goto("/");
        const help = page
          .getByRole("banner")
          .getByRole("link", { name: "使用說明", exact: true });
        const heading = page.getByRole("heading", {
          name: "使用說明",
          level: 1,
        });
        const back = page.getByRole("link", { name: "返回搜尋" });
        const activate = (link: Locator) =>
          device === "mobile" ? link.tap() : link.click();

        // Exercise pointer activation on platforms that do not focus links
        // before the application moves focus to the new page.
        await textbox(page).focus();
        await help.evaluate((link) =>
          link.addEventListener(
            "mousedown",
            (event) => event.preventDefault(),
            {
              once: true,
            },
          ),
        );
        await activate(help);
        await expect(heading).toBeFocused();
        await expect(heading).toHaveCSS("outline-style", "none");
        await capture(page, `${device}-${scheme}`, "help-pointer");
        await activate(back);
        await expect(help).toBeFocused();
        await expect(help).toHaveCSS("outline-style", "none");

        await help.press("Enter");
        await expect(heading).toBeFocused();
        await expect(heading).toHaveCSS("outline-style", "none");
        await back.press("Enter");
        await expect(help).toBeFocused();
        await expect(help).toHaveCSS("outline-style", "solid");
      });
    });

    test(`load more at the bottom of results: ${device} ${scheme}`, async ({
      page,
    }) => {
      await page.setViewportSize(viewport);
      await page.emulateMedia({ colorScheme: scheme, reducedMotion: "reduce" });
      await page.goto("/");
      await search(page, "氣候觀測樣本");
      const more = page.getByRole("button", { name: "載入更多結果" });
      await expect(more).toBeVisible();
      await verifyLayout(page, viewport.width);
      await page.evaluate(() => document.fonts.ready.then(() => undefined));
      await more.scrollIntoViewIfNeeded();
      await page.screenshot({
        path: `${output}/${device}-${scheme}-show-more.png`,
        animations: "disabled",
      });

      await more.click();
      await expect(page.locator(".result-total").last()).toContainText(
        "10 筆較相關",
      );
      await expect(
        page.getByText("已載入更多結果", { exact: true }),
      ).toBeVisible();
      await expect(page.locator(".message.user")).toHaveText([
        "你的搜尋氣候觀測樣本複製連結修改這個問題",
      ]);
      await expect(page.locator(".previous-results")).toHaveCount(0);
      await expect(page.locator(".result-card")).toHaveCount(20);
      await verifyLayout(page, viewport.width);
      await capture(page, `${device}-${scheme}`, "results-expanded");
    });

    test(`long description disclosure: ${device} ${scheme}`, async ({
      page,
    }) => {
      await page.setViewportSize(viewport);
      await page.emulateMedia({ colorScheme: scheme, reducedMotion: "reduce" });
      await previewFixture(page);
      await citationFixture(page);
      await page.goto("/");
      await search(page, descriptionQuery);

      const heading = page.getByRole("heading", { name: descriptionTitle });
      const card = page.getByRole("article").filter({ has: heading });
      const button = card.getByRole("button", { name: /^(展開|收合)描述：/ });
      const excerpt = card.getByText(longDescription, { exact: true });
      const weak = page.getByRole("button", {
        name: "查看其他 3 筆可能相關的結果",
      });
      const clipped = () =>
        excerpt.evaluate(
          (element) => element.scrollHeight > element.clientHeight,
        );
      await expect(button).toHaveCSS("background-color", "rgba(0, 0, 0, 0)");
      await expect(button).toHaveCSS("border-top-width", "0px");
      for (const property of ["color", "font-size", "min-height"]) {
        const value = await weak.evaluate(
          (element, name) => getComputedStyle(element).getPropertyValue(name),
          property,
        );
        await expect(button).toHaveCSS(property, value);
      }
      await expect(button).toHaveAttribute("aria-expanded", "false");
      await expect(button).toHaveText("展開描述");
      await expect(button).toHaveAccessibleName(
        `展開描述：${descriptionTitle}`,
      );
      const descriptionId = await button.getAttribute("aria-controls");
      expect(descriptionId).toBeTruthy();
      await expect(excerpt).toHaveAttribute("id", descriptionId!);
      expect(await clipped()).toBe(true);
      await verifyCitationLines(page);
      await page.mouse.move(0, 0);
      const prefix = `${device}-${scheme}`;
      await capture(page, prefix, "description-collapsed");

      // The keyboard follows the card from top to bottom.
      await heading.getByRole("link").focus();
      await page.keyboard.press("Tab");
      const back = card.getByRole("link", { name: "回到 AI 摘要" });
      await expect(back).toBeFocused();
      await page.keyboard.press("Tab");
      await expect(card.locator(".cite")).toBeFocused();
      await page.keyboard.press("Tab");
      await expect(button).toBeFocused();
      await expect(button).toHaveCSS("outline-style", "solid");
      await expect(button).toHaveCSS("outline-width", "2px");
      const background = await card.evaluate(
        (element) => getComputedStyle(element).backgroundColor,
      );
      await verifyDescriptionContrast(button, background);

      await page.keyboard.press("Enter");
      await expect(button).toHaveAttribute("aria-expanded", "true");
      await expect(button).toHaveText("收合描述");
      await expect(button).toHaveAccessibleName(
        `收合描述：${descriptionTitle}`,
      );
      await expect(button).toBeFocused();
      expect(await clipped()).toBe(false);
      await verifyDescriptionContrast(button, background);
      await capture(page, prefix, "description-expanded");

      await page.keyboard.press("Space");
      await expect(button).toHaveAttribute("aria-expanded", "false");
      await expect(button).toBeFocused();
      expect(await clipped()).toBe(true);
      await button.hover();
      await expect(button).toHaveCSS("text-decoration-line", "underline");
      await verifyDescriptionContrast(button, background);
      await button.click();
      await expect(button).toHaveAttribute("aria-expanded", "true");
    });

    test(`expanded result details: ${device} ${scheme}`, async ({ page }) => {
      await page.setViewportSize(viewport);
      await page.emulateMedia({ colorScheme: scheme, reducedMotion: "reduce" });
      await previewFixture(page);
      await page.goto("/");
      await search(page, detailsQuery);
      const results = page.locator(".results").last();
      await expect(overview(page).getByRole("link")).toHaveText(["1", "2"]);
      await expect(results.locator(".result-total")).toContainText(
        "2 筆較相關",
      );
      await expect(results.locator(".result-card:visible")).toHaveCount(2);
      await expect(
        results.getByRole("button", { name: "查看其他 3 筆可能相關的結果" }),
      ).toBeVisible();
      await expect(results.locator(".conditions")).toHaveCount(1);
      const applied = results.getByRole("group", { name: "這次的搜尋條件" });
      await expect(applied.locator(".applied-item")).toHaveText([
        "資料涵蓋與 2020～2025 年重疊",
        "至少列有 CSV",
      ]);
      for (const label of ["2020～2025 年", "CSV"]) {
        await expect(applied.getByText(label, { exact: true })).toHaveCount(1);
        await expect(
          applied.getByRole("button", { name: `移除條件：${label}` }),
        ).toBeVisible();
      }
      await expect(results.locator(".condition-caption")).toHaveText(
        "未套用：語言",
      );
      const note = results.getByText(/偏好沒有當成篩選條件/);
      await expect(note).toBeHidden();
      const about = results.getByText("關於這次結果", { exact: true });
      await about.press("Enter");
      await expect(note).toBeVisible();
      await verifyLayout(page, viewport.width);
      await about.blur();
      if (scheme === "light")
        await capture(page, `${device}-light`, "result-details");
    });
  }
}

async function savedExport(page: Page) {
  const summary = page.locator(".result-export > summary");
  await expect(summary).toBeVisible();
  await summary.click();
  const pending = page.waitForEvent("download");
  await page.getByRole("button", { name: "下載清單 JSON" }).click();
  const file = await pending;
  return JSON.parse(await readFile((await file.path())!, "utf8"));
}

async function expectExport(
  page: Page,
  turnVersion: number,
  dataVersion?: string,
) {
  const metadata = (await savedExport(page)).metadata;
  expect(metadata.turn_version).toBe(turnVersion);
  expect(metadata).not.toHaveProperty("api_revision");
  expect(metadata).not.toHaveProperty("bff_revision");
  expect(metadata.data_version).toBe(dataVersion);
}

async function expectSlimSearch(response: Response) {
  expect(response.status()).toBe(200);
  expect(response.headers()["x-bff-revision"]).toBeUndefined();
  const { result } = await response.json();
  expect(result).not.toHaveProperty("revision");
  expect(result.timing_ms).toEqual({ total: expect.any(Number) });
  expect(result.search).not.toHaveProperty("catalog_manifest_sha256");
  expect(result.search).not.toHaveProperty("filter_scope");
  expect(result.search.data_version).toMatch(/^data-[0-9a-f]{24}$/);
  expect(result.state.formats.include).toEqual(["CSV"]);
  return result.search.data_version as string;
}

async function expectGeneralOrder(page: Page) {
  await expect(
    page
      .getByText("這次沒有使用模型排序，較相符的資料集可能排在後面。", {
        exact: true,
      })
      .filter({
        visible: true,
      }),
  ).toBeVisible();
}

test("the browser keeps its token through an interrupted turn and recovery", async ({
  page,
}) => {
  await page.goto("/");
  const opened = page.waitForResponse("**/api/session");
  const initialTurn = page.waitForResponse("**/api/turn");
  await search(page, "排序逾時測試");
  const { token } = await (await opened).json();
  expect(token).toBeTruthy();
  const first = await (await initialTurn).json();
  await expectExport(page, 1, first.result.search.data_version);
  await expectGeneralOrder(page);

  const followup = page.waitForResponse("**/api/turn");
  await search(page, "只要 CSV");
  const turn = await followup;
  expect(turn.request().headers().authorization).toBe("Bearer " + token);
  expect(turn.request().postDataJSON().version).toBe(1);
  const dataVersion = await expectSlimSearch(turn);
  await expectExport(page, 2, dataVersion);
  await expectGeneralOrder(page);

  let attempt: string | undefined;
  await page.route("**/api/turn", async (route) => {
    attempt = route.request().headers()["x-search-turn"];
    expect((await route.fetch()).status()).toBe(200);
    await route.abort();
  });
  const recovery = page.waitForResponse(
    (response) =>
      response.url().endsWith("/api/session") &&
      response.request().method() === "GET",
  );
  await search(page, "改為 2024 年");
  const recovered = await recovery;
  // The lookup carries the version and ID of the interrupted submission.
  expect(attempt?.split(":")).toEqual([
    "v2",
    "2",
    expect.stringMatching(/^[0-9a-f]{32}$/),
  ]);
  const lookup = recovered.request().headers();
  expect(lookup.authorization).toBe("Bearer " + token);
  expect(lookup["x-search-turn"]?.replace(/^v2:/, "")).toBe(
    attempt!.replace(/^v2:/, ""),
  );
  expect(await expectSlimSearch(recovered)).toBe(dataVersion);
  await expectExport(page, 3, dataVersion);
  await expectGeneralOrder(page);

  await page.unroute("**/api/turn");
  const rollback = page.waitForResponse("**/api/turn");
  await search(page, "取消時間");
  const restored = await rollback;
  expect(restored.status()).toBe(200);
  expect(restored.request().headers().authorization).toBe("Bearer " + token);
  expect(restored.request().postDataJSON().version).toBe(3);
  const rolledBack = await restored.json();
  await expectExport(page, 4, rolledBack.result.search.data_version);
  await expectGeneralOrder(page);
});
