import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";
import type { Page, Route } from "@playwright/test";
import { join } from "node:path";
import type { Reply } from "../src/api";
import { privateAccess } from "./access-fixture";

const viewports = {
  desktop: { width: 1280, height: 900 },
  mobile: { width: 390, height: 844 },
};
const schemes = ["light", "dark"] as const;
const title = "臺灣颱風路徑觀測資料";
const output = "test-results/ui-preview";
const baseline = process.env.DEPOSITAR_VISUAL_BASE_DIST;
const textbox = (page: Page) =>
  page.getByRole("textbox", { name: "搜尋或追問" });
const overview = (page: Page) => page.getByRole("region", { name: "AI 摘要" });

async function syntheticResults(route: Route) {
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
  await route.fulfill({ response, json: reply });
}

async function previewFixture(page: Page, hold?: Promise<void>) {
  await page.route("**/api/access", (route) =>
    route.fulfill({ json: privateAccess }),
  );
  await page.route("**/api/turn", async (route) => {
    const { query } = route.request().postDataJSON();
    if (query === "找空氣品質資料") {
      await route.fulfill({
        status: 503,
        json: { error: { code: "upstream_unavailable" } },
      });
    } else if (query === "颱風路徑") {
      await hold;
      await syntheticResults(route);
    } else {
      await route.continue();
    }
  });
}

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
      await style.evaluate((element) => element.remove());
    }
  }
}

async function verifyHomeBrand(page: Page, height: number) {
  const heading = page.getByRole("heading", { name: "depositar AI" });
  const subtitle = page.getByText("用一句話搜尋 depositar 的研究資料");
  await expect(subtitle).toBeVisible();
  await expect(page.locator("header img")).toHaveCount(0);
  const logo = heading.locator("img");
  await expect(logo).toBeVisible();
  const dimensions = await logo.evaluate((element: HTMLImageElement) => ({
    natural: element.naturalWidth,
    width: element.width,
    height: element.height,
  }));
  expect(dimensions.natural).toBeGreaterThan(0);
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
  const topics = page.getByRole("region", { name: "搜尋主題" });
  const top = (await heading.boundingBox())!.y;
  const bottom = (await topics.boundingBox())!;
  const center = (top + bottom.y + bottom.height) / 2 / height;
  expect(center).toBeGreaterThanOrEqual(0.35);
  expect(center).toBeLessThanOrEqual(0.4);
  await expect(
    page.getByRole("contentinfo").getByRole("link", { name: "探索 depositar" }),
  ).toHaveAttribute("href", "https://data.depositar.io");
  return logo.getAttribute("src");
}

async function verifyResultBrand(page: Page, logoPath: string) {
  const brand = page
    .locator("header")
    .getByRole("link", { name: "depositar AI 首頁" });
  await expect(brand.getByText("depositar AI")).toBeVisible();
  const logo = brand.locator("img");
  await expect(logo).toBeVisible();
  await expect(logo).toHaveAttribute("src", logoPath);
  const titleLink = page
    .getByRole("heading", { name: title })
    .getByRole("link");
  await expect(titleLink).toHaveCSS("text-decoration-line", "none");
  await expect(titleLink).toHaveCSS("font-weight", "700");
  const accent = await page
    .getByRole("link", { name: "探索 depositar" })
    .evaluate((element) => getComputedStyle(element).color);
  await expect(titleLink).toHaveCSS("color", accent);
  await titleLink.hover();
  await expect(titleLink).toHaveCSS("text-decoration-line", "underline");
  await page.mouse.move(0, 0);
}

test("the first clarification lets users choose a result limit and retry it", async ({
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
          json: { error: { code: "upstream_unavailable" } },
        })
      : route.continue();
  });
  await page.goto("/");
  await expect(page.getByLabel("結果數")).toHaveCount(0);
  await search(page, "只要附近的資料");
  await expect(page.locator(".clarification")).toContainText(
    "新條件尚未套用。",
  );
  await expect(page.locator(".results")).toHaveCount(0);

  const limit = page.locator(".composer").getByLabel("結果數");
  await expect(limit).toHaveValue("10");
  await verifyLayout(page, viewports.mobile.width);
  await limit.selectOption("20");
  await search(page, "颱風路徑");
  const alert = page.getByRole("alert");
  await expect(alert).toContainText("搜尋服務暫時無法使用");
  expect(turns).toEqual([
    { query: "只要附近的資料", top_k: 10 },
    { query: "颱風路徑", top_k: 20 },
  ]);

  await limit.selectOption("5");
  await alert.getByRole("button", { name: "重試這次搜尋" }).click();
  await expect(page.locator(".results")).toBeVisible();
  expect(turns).toHaveLength(3);
  expect(turns[2]).toEqual(turns[1]);
  await expect(page.getByLabel("結果數")).toHaveValue("5");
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
    test(`search UI preview and contrast: ${device} ${scheme}`, async ({
      page,
    }) => {
      await page.setViewportSize(viewport);
      await page.emulateMedia({ colorScheme: scheme, reducedMotion: "reduce" });
      let release = () => {};
      const hold = new Promise<void>((resolve) => {
        release = resolve;
      });
      await previewFixture(page, hold);
      await page.goto("/");
      await expect(textbox(page)).toBeEnabled();
      await expect(page.locator("html")).toHaveCSS("color-scheme", scheme);
      await expect(page.getByLabel("結果數")).toHaveCount(0);
      await expect(page.locator(".trace-choice")).toHaveCount(0);
      await expect(page.getByText(/不建立永久對話記憶/)).toBeHidden();
      const logoPath = await verifyHomeBrand(page, viewport.height);
      const prefix = `after-${device}-${scheme}`;
      await verifyLayout(page, viewport.width);
      await verifyGlowContrast(page);
      await capture(page, prefix, "home");

      const help = page.locator("header").getByText("說明", { exact: true });
      await help.press("Enter");
      await expect(page.getByText(/不建立永久對話記憶/)).toBeVisible();
      await help.press("Enter");
      const request = page.waitForRequest(
        (item) => item.url().endsWith("/api/turn") && item.method() === "POST",
      );
      await search(page, "颱風路徑");
      try {
        expect((await request).postDataJSON().top_k).toBe(10);
        await expect(page.locator(".skeleton")).toBeVisible();
        await expect(page.getByRole("status")).toContainText(
          "正在處理你的搜尋",
        );
      } finally {
        release();
      }
      await expect(overview(page).getByRole("link")).toHaveText(["1", "2"]);
      await expect(page.getByRole("heading", { name: title })).toBeVisible();
      await expect(
        page.locator(".result-note").getByLabel("結果數"),
      ).toHaveValue("10");
      await verifyResultBrand(page, logoPath!);
      await verifyLayout(page, viewport.width);
      await capture(page, prefix, "results");

      await search(page, "只要附近的資料");
      const clarification = page.locator(".clarification");
      await expect(clarification).toContainText("新條件尚未套用。");
      await verifyLayout(page, viewport.width);
      await capture(page, prefix, "clarification");

      await page.getByLabel("結果數").selectOption("20");
      await page.getByRole("button", { name: "新搜尋" }).click();
      await expect(page.getByLabel("結果數")).toHaveCount(0);
      const nextRequest = page.waitForRequest(
        (item) => item.url().endsWith("/api/turn") && item.method() === "POST",
      );
      await search(page, "找空氣品質資料");
      expect((await nextRequest).postDataJSON().top_k).toBe(10);
      await expect(page.getByRole("alert")).toContainText(
        "搜尋服務暫時無法使用",
      );
      await expect(
        page.getByRole("button", { name: "重試這次搜尋" }),
      ).toBeEnabled();
      await verifyLayout(page, viewport.width);
      await capture(page, prefix, "error");
    });
  }

  if (baseline) {
    test(`search UI before comparison: ${device} light`, async ({
      page,
      baseURL,
    }) => {
      await page.setViewportSize(viewport);
      await page.emulateMedia({
        colorScheme: "light",
        reducedMotion: "reduce",
      });
      await page.route(new URL("/", baseURL).href, (route) =>
        route.fulfill({ path: join(baseline, "index.html") }),
      );
      await page.route(
        (url) =>
          url.origin === new URL(baseURL!).origin &&
          /^\/assets\/[\w.-]+$/.test(url.pathname),
        (route) =>
          route.fulfill({
            path: join(baseline, new URL(route.request().url()).pathname),
          }),
      );
      await previewFixture(page);
      await page.goto("/");
      await expect(textbox(page)).toBeEnabled();
      const prefix = `before-${device}-light`;
      await capture(page, prefix, "home");
      await search(page, "颱風路徑");
      await expect(overview(page).getByRole("link")).toHaveText(["1", "2"]);
      await expect(page.getByRole("heading", { name: title })).toBeVisible();
      await capture(page, prefix, "results");
    });
  }
}
