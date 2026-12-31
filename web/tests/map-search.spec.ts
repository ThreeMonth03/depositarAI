import type { Page } from "@playwright/test";
import { expect, test } from "@playwright/test";

import { boxKey } from "../src/map-area";
import { pauseClock, privateAccess } from "./access-fixture";
import { composerReady, openDetails, pressEnter } from "./ask";
import { paletteColor } from "./color-contrast";
import { conditions, fixture, reply, results } from "./english-fixture";
import { serveAccess } from "./fixture-replies";

test("a box must still have an area after rounding for the search", () => {
  expect(boxKey([120, 22, 120.00000001, 23])).toBeUndefined();
  expect(boxKey([120, 22, 121, 22])).toBeUndefined();
  expect(boxKey([120, 22, 120.0000001, 23])).toBe(
    "bbox:120.0000000,22.0000000,120.0000001,23.0000000",
  );
});

const map = (page: Page) =>
  page.getByRole("region", { name: "搜尋範圍地圖", exact: true });
const input = (page: Page) => page.getByRole("textbox", { name: "搜尋或追問" });
const latest = (page: Page) => page.locator(".message.assistant").last();
/** The button of the place, or the label of the place that is set. */
const area = (page: Page) =>
  latest(page)
    .locator(".condition-tools")
    .getByRole("button", {
      name: /^(地區|修改條件：(北部|臺北市.*|地圖框選))$/,
    });
const panel = (page: Page) =>
  latest(page).locator(".condition-tools").getByRole("form");
const boxButton = (page: Page) =>
  panel(page).getByRole("button", { name: "框選範圍", exact: true });
const apply = (page: Page) =>
  panel(page).getByRole("button", { name: "套用並搜尋", exact: true });

async function query(page: Page, text: string) {
  await input(page).fill(text);
  await expect(page.getByRole("search").getByRole("button")).toBeEnabled();
  await input(page).press("Enter");
}

async function showFilters(page: Page) {
  const tools = latest(page).locator(".condition-tools");
  await expect(tools).toBeVisible();
  const more = tools.locator(".filter-disclosure");
  if (page.viewportSize()!.width <= 640) await more.click();
}

test("draws the map only when the results Area panel opens", async ({
  page,
  baseURL,
}) => {
  const origin = new URL(baseURL!).origin;
  const thirdParty: string[] = [];
  const mapAssets: string[] = [];
  page.on("request", (request) => {
    const url = new URL(request.url());
    if (/^https?:$/.test(url.protocol) && url.origin !== origin)
      thirdParty.push(url.origin);
    if (/\/(map-canvas-|basemap\.json-)/.test(url.pathname))
      mapAssets.push(url.pathname);
  });
  await page.goto("/");
  await expect(input(page)).toBeEnabled();
  await expect(
    page.getByRole("button", { name: "地區", exact: true }),
  ).toHaveCount(0);
  await expect(
    page.getByRole("button", { name: "地圖範圍", exact: true }),
  ).toHaveCount(0);
  expect(mapAssets).toEqual([]);
  await query(page, "北部的地圖土壤樣本");
  await expect(area(page)).toBeEnabled();
  await expect(
    page.locator(".composer-area button", { hasText: /地區|地圖/ }),
  ).toHaveCount(0);
  // The program of the map comes early, but not the large base map.
  await expect
    .poll(() => mapAssets)
    .toEqual(expect.arrayContaining([expect.stringMatching(/\.js$/)]));
  expect(mapAssets.join()).not.toContain("basemap");
  await pressEnter(area(page));
  await expect(boxButton(page)).toBeEnabled();
  await expect(map(page).locator(".map-selection").first()).toBeVisible();
  expect(mapAssets).toEqual(
    expect.arrayContaining([
      expect.stringMatching(/\/map-canvas-.*\.js$/),
      expect.stringMatching(/\/map-canvas-.*\.css$/),
      expect.stringMatching(/\/basemap\.json-.*\.gz$/),
    ]),
  );
  await page.keyboard.press("Escape");
  await expect(area(page)).toBeFocused();
  await expect(area(page)).toHaveAttribute("aria-expanded", "false");
  await pressEnter(area(page));
  await expect(panel(page)).toBeVisible();
  await pressEnter(area(page));
  await expect(panel(page)).toHaveCount(0);
  expect(thirdParty).toEqual([]);
});

const laterParts = /\/assets\/(?:map-canvas|locale-en)-.*\.(?:js|css)$/;

test("a release after the first result takes no part of the page away", async ({
  page,
}) => {
  const loaded = new Set<string>();
  page.on("requestfinished", (request) => {
    if (laterParts.test(request.url())) loaded.add(request.url());
  });
  await page.goto("/");
  await query(page, "北部的地圖土壤樣本");
  await expect.poll(() => loaded.size).toBe(3);
  await page.route(laterParts, (route) => route.fulfill({ status: 404 }));
  await pressEnter(area(page));
  await expect(map(page).locator(".map-selection").first()).toBeVisible();
  await page.getByRole("button", { name: "English" }).click();
  await expect(
    page.getByRole("button", { name: "Edit filter: Northern Taiwan" }),
  ).toBeVisible();
});

for (const state of ["complete", "interactive", "saving data"])
  test(`a missing map leaves the results of a page that is ${state}`, async ({
    page,
  }) => {
    const errors: string[] = [];
    page.on("pageerror", (error) => errors.push(error.message));
    let loads = 0;
    page.on("request", (request) => {
      if (request.isNavigationRequest()) loads++;
    });
    await pauseClock(page);
    const saving = state === "saving data";
    if (saving)
      await page.addInitScript(() => {
        Object.defineProperty(navigator, "connection", {
          value: { saveData: true },
        });
      });
    await page.addInitScript(() => {
      // A failed stylesheet can prevent the map module itself from loading.
      let handled = 0;
      window.addEventListener("vite:preloadError", () => {
        document.documentElement.dataset.failures = String(++handled);
      });
    });
    const missing = new Set<string>();
    await page.route(laterParts, (route) => {
      missing.add(route.request().url());
      return route.fulfill({ status: 404 });
    });
    // An image that never arrives keeps the page from being complete.
    await page.route("**/never.svg", () => {});
    if (state === "interactive")
      await page.addInitScript(() => {
        new Image().src = "/never.svg";
      });
    await page.goto("/", { waitUntil: "domcontentloaded" });
    await query(page, "北部的地圖土壤樣本");
    const card = latest(page).locator(".result-card").first();
    await expect(card).toBeVisible();
    await page.clock.runFor(1000);
    if (!saving) {
      await expect.poll(() => missing.size).toBe(3);
      await expect(page.locator("html")).toHaveAttribute("data-failures", "2");
    }
    await expect
      .poll(() => page.evaluate(() => document.readyState))
      .toBe(state === "interactive" ? "interactive" : "complete");
    // A page that takes itself for broken loads again within three seconds.
    await page.clock.runFor(3500);
    expect(loads).toBe(1);
    await expect(page.locator(".start-notice")).toBeHidden();
    // With Save-Data the release happens before the first request for a map.
    if (saving) expect(missing.size).toBe(0);

    await page.clock.resume();
    await pressEnter(area(page));
    await expect(panel(page).locator(".map-load-status")).toHaveText(
      "地圖無法載入。仍可選縣市或輸入座標。",
    );
    if (saving) {
      expect([...missing].some((url) => url.includes("map-canvas"))).toBe(true);
      expect([...missing].some((url) => url.includes("locale-en"))).toBe(false);
    }
    await expect(
      panel(page).getByRole("button", { name: "使用目前顯示的範圍" }),
    ).toBeDisabled();
    await expect(card).toBeVisible();
    await panel(page).getByLabel("縣市").selectOption({ label: "臺北市" });
    await apply(page).click();
    await expect(
      latest(page).getByRole("button", { name: "移除條件：臺北市" }),
    ).toBeVisible();
    expect(errors).toEqual([]);
  });

for (const catalog of ["Taiwan", "world", "France"])
  for (const step of ["opening", "resizing"])
    test(`the first ${catalog} view shows the catalog after ${step}`, async ({
      page,
    }) => {
      const resized = step === "resizing";
      await page.setViewportSize({
        width: resized ? 680 : 1280,
        height: resized ? 900 : 620,
      });
      if (catalog !== "Taiwan") {
        if (catalog === "France")
          await page.route("**/?lang=zh-TW", async (route) => {
            const response = await route.fetch();
            const body = (await response.text()).replace(
              "</head>",
              '<meta name="site" data-key="map" ' +
                'content="[-5.2,41.3,9.6,51.1]"></head>',
            );
            await route.fulfill({ response, body });
          });
        await fixture(page, (route) => reply(route, results({})));
        await serveAccess(page, {
          ...privateAccess,
          site: {
            address: "https://example.test",
            name: { zh: "資料", en: "Data" },
            title: "Search",
          },
        });
      }
      await page.goto("/?lang=zh-TW");
      await query(page, "地圖土壤樣本");
      await showFilters(page);
      await area(page).click();
      const visible = panel(page).getByRole("button", {
        name: "使用目前顯示的範圍",
      });
      await expect(visible).toBeEnabled();
      if (resized) {
        await page.setViewportSize({ width: 1280, height: 620 });
        await expect(map(page)).toHaveCSS("height", "224px");
        await page.evaluate(
          () => new Promise((done) => requestAnimationFrame(() => done(null))),
        );
      }
      if (catalog !== "Taiwan") {
        const canvas = map(page);
        await expect
          .poll(() =>
            canvas.locator(".map-land").evaluateAll((paths) => {
              const box = paths[0]
                ?.closest(".map-canvas")
                ?.getBoundingClientRect();
              if (!box) return 0;
              return paths.filter((path) => {
                const land = path.getBoundingClientRect();
                return (
                  land.width > 0 &&
                  land.height > 0 &&
                  land.left < box.right &&
                  land.right > box.left &&
                  land.top < box.bottom &&
                  land.bottom > box.top
                );
              }).length;
            }),
          )
          .toBeGreaterThan(catalog === "world" ? 20 : 0);
        await visible.click();
        await expect(panel(page).getByRole("alert")).toBeVisible();
        return;
      }
      await visible.click();
      await expect(panel(page).getByRole("alert")).toHaveCount(0);
      await expect(map(page).locator(".map-selection")).toBeVisible();
      await expect(apply(page)).toBeEnabled();
    });

test("the keyboard can preview the visible area and hear the counts", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1280, height: 900 });
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.goto("/");
  await expect(input(page)).toBeEnabled();
  await query(page, "地圖土壤樣本");
  await pressEnter(area(page));
  const visible = panel(page).getByRole("button", {
    name: "使用目前顯示的範圍",
  });
  await expect(visible).toBeEnabled();
  await panel(page)
    .getByRole("button", { name: "顯示世界", exact: true })
    .press("Enter");
  await visible.press("Enter");
  await expect(panel(page).getByRole("alert")).toHaveText(
    "目前顯示的範圍太大，每邊最長 10°。請放大地圖再試一次。",
  );
  await expect(visible).toBeFocused();
  await expect(apply(page)).toBeDisabled();
  await panel(page)
    .getByRole("button", { name: "顯示臺灣", exact: true })
    .press("Enter");
  await map(page).press("+");
  await map(page).press("ArrowRight");
  await visible.press("Enter");
  await expect(visible).toBeFocused();
  const status = panel(page).getByRole("status");
  for (const name of ["西界經度", "南界緯度", "東界經度", "北界緯度"])
    await expect(status).toContainText(name);
  await expect(panel(page).getByRole("alert")).toHaveCount(0);
  await expect(map(page).locator(".map-selection")).toBeVisible();
  await expect(apply(page)).toBeEnabled();
  const request = page.waitForRequest("**/api/turn");
  await apply(page).press("Enter");
  expect((await request).postDataJSON()).toMatchObject({
    edit: {
      op: "add",
      value: { group: "place", area: expect.stringMatching(/^bbox:/) },
    },
  });
  await expect(page.locator(".turn-announcement")).toContainText(
    "1 筆在框選範圍內，1 筆無法確認",
  );
});

test("preview removing and restoring the same box before each search", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1280, height: 900 });
  await page.goto("/");
  await expect(input(page)).toBeEnabled();
  await query(page, "地圖土壤樣本");
  await area(page).click();
  for (const [name, value] of Object.entries({
    西界經度: "139.5",
    南界緯度: "35.5",
    東界經度: "140",
    北界緯度: "36",
  }))
    await panel(page).getByRole("spinbutton", { name }).fill(value);
  await panel(page).getByRole("button", { name: "預覽座標" }).click();
  await apply(page).click();
  await expect(latest(page).getByText(/框選範圍內/)).toBeVisible();
  const requests: unknown[] = [];
  page.on("request", (request) => {
    if (new URL(request.url()).pathname === "/api/turn")
      requests.push(request.postDataJSON());
  });
  await area(page).click();
  const clear = panel(page).getByRole("button", {
    name: "搜尋時不限制這個範圍",
  });
  const west = panel(page).getByRole("spinbutton", { name: "西界經度" });
  await clear.press("Enter");
  await west.fill("139");
  await expect(apply(page)).toBeDisabled();
  await clear.press("Enter");
  await expect(apply(page)).toBeEnabled();
  await expect(panel(page).getByRole("status")).toContainText(
    "搜尋時不限制這個範圍",
  );
  await expect(map(page).locator(".map-selection")).toHaveCount(0);
  expect(requests).toEqual([]);
  await apply(page).click();
  await expect(
    latest(page).getByRole("link", { name: "臺北土壤樣本", exact: true }),
  ).toBeVisible();
  await expect(page.locator(".message.user").last()).toContainText(
    "移除條件：地圖框選",
  );
  expect(requests[0]).toMatchObject({
    edit: { op: "remove", id: expect.any(String) },
  });
  await area(page).click();
  const restore = panel(page).getByRole("button", { name: "恢復範圍" });
  await restore.press("Enter");
  await expect(west).toBeFocused();
  await west.fill("139");
  await expect(apply(page)).toBeDisabled();
  await restore.press("Enter");
  await expect(west).toBeFocused();
  await expect(apply(page)).toBeEnabled();
  await expect(panel(page).getByRole("status")).toContainText("西界經度 139.5");
  await expect(map(page).locator(".map-selection")).toBeVisible();
  expect(requests).toHaveLength(1);
  await apply(page).click();
  await expect(latest(page).getByText(/框選範圍內/)).toBeVisible();
  expect(requests[1]).toMatchObject({
    edit: {
      op: "add",
      value: { group: "place", area: boxKey([139.5, 35.5, 140, 36]) },
    },
  });
});

test("clear focuses coordinates without a county list", async ({ page }) => {
  const place = boxKey([120, 23, 121, 24])!;
  await fixture(page, (route) =>
    reply(
      route,
      results({
        applied_conditions: { ...conditions, place },
      }),
    ),
  );
  await serveAccess(page, {
    ...privateAccess,
    site: {
      address: "https://example.test",
      name: { zh: "資料", en: "Data" },
      title: "Search",
    },
  });
  await page.goto("/?lang=zh-TW");
  await query(page, "雨量");
  await showFilters(page);
  await area(page).click();
  await expect(panel(page).getByRole("combobox")).toHaveCount(0);
  await panel(page)
    .getByRole("button", { name: "搜尋時不限制這個範圍" })
    .press("Enter");
  await expect(
    panel(page).getByRole("spinbutton", { name: "西界經度" }),
  ).toBeFocused();
});

test("one card shades its counties beneath the search outline locally", async ({
  page,
}) => {
  await page.goto("/");
  await expect(input(page)).toBeEnabled();
  await query(page, "北部的地圖土壤樣本");
  const card = latest(page)
    .getByRole("article")
    .filter({ hasText: "臺北土壤樣本" });
  await openDetails(card);
  const show = card.getByText("在地圖上看");
  await expect(show).toBeVisible();
  const requests: string[] = [];
  page.on("request", (request) => {
    if (new URL(request.url()).pathname === "/api/turn")
      requests.push(request.url());
  });
  await show.press("Enter");
  await expect(card.getByRole("region", { name: "涵蓋的縣市" })).toBeVisible();
  await expect(card.locator(".map-coverage")).toHaveCount(1);
  await expect(card.locator(".map-selection").first()).toBeVisible();
  await show.press("Enter");
  await expect(card.locator(".map-canvas")).toHaveCount(0);
  expect(requests).toEqual([]);
});

test("drawing applies to the current result and keeps the two result groups", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1280, height: 900 });
  await page.goto("/");
  await expect(input(page)).toBeEnabled();
  await query(page, "北部的地圖土壤樣本");
  await expect(
    latest(page).getByRole("button", { name: "移除條件：北部" }),
  ).toBeVisible();
  await area(page).click();
  await expect(boxButton(page)).toBeEnabled();
  await expect(map(page).locator(".map-selection").first()).toBeVisible();
  const selection = map(page).locator(".map-selection").first();
  for (const colorScheme of ["light", "dark"] as const) {
    await page.emulateMedia({ colorScheme });
    const accent = await paletteColor(page, "--accent");
    await expect(selection).toHaveCSS("stroke", accent);
  }
  await page.emulateMedia({ forcedColors: "active" });
  await expect(selection).toHaveCSS("fill", "none");
  await expect(selection).toHaveCSS("stroke-width", "3px");
  await expect(selection).not.toHaveCSS("stroke-dasharray", "none");
  await page.emulateMedia({ forcedColors: "none" });
  await expect(area(page).locator(".disclosure-caret")).not.toHaveCSS(
    "transform",
    "none",
  );
  await boxButton(page).click();
  await expect(
    panel(page).getByRole("button", { pressed: true }),
  ).toContainText("✓");
  await map(page).scrollIntoViewIfNeeded();
  const bounds = (await map(page).boundingBox())!;
  await page.mouse.move(
    bounds.x + bounds.width * 0.08,
    bounds.y + bounds.height * 0.16,
  );
  await page.mouse.down();
  await page.mouse.move(
    bounds.x + bounds.width * 0.8,
    bounds.y + bounds.height * 0.84,
    { steps: 8 },
  );
  await page.mouse.up();
  await expect(panel(page).getByRole("status")).toContainText("地圖框選");
  const request = page.waitForRequest("**/api/turn");
  await apply(page).click();
  expect((await request).postDataJSON()).toMatchObject({
    edit: {
      op: "update",
      value: { group: "place", area: expect.stringMatching(/^bbox:/) },
    },
  });
  await expect(
    latest(page).getByText(/1 筆在框選範圍內，1 筆無法確認/),
  ).toBeVisible();
  await expect(
    latest(page).getByRole("link", { name: "臺北土壤樣本", exact: true }),
  ).toBeVisible();
  await expect(
    latest(page).getByRole("link", { name: "東京土壤樣本", exact: true }),
  ).toHaveCount(0);
  const unknown = latest(page).getByRole("link", {
    name: "未標示位置的土壤樣本",
    exact: true,
  });
  await expect(unknown).toBeHidden();
  await latest(page)
    .getByRole("button", { name: "看更多", exact: true })
    .press("Enter");
  await expect(unknown).toBeVisible();
  await composerReady(page);
  await query(page, "請繼續搜尋");
  await expect(
    latest(page).getByText(/1 筆在框選範圍內，1 筆無法確認/),
  ).toBeVisible();
  await expect(map(page)).toHaveCount(0);
});

test("chooses the intended district from the notice with the keyboard", async ({
  page,
}) => {
  await page.goto("/");
  await expect(input(page)).toBeEnabled();
  await query(page, "中正區附近的地圖土壤樣本");
  const notice = latest(page)
    .locator(".turn-notice")
    .filter({ hasText: "中正區" });
  await expect(notice.getByRole("button")).toHaveCount(2);
  await expect(
    notice.getByRole("button", { name: "選擇基隆市中正區並重新搜尋" }),
  ).toBeVisible();
  const choice = notice.getByRole("button", {
    name: "選擇臺北市中正區並重新搜尋",
  });
  await expect(choice).toHaveText("臺北市中正區");
  const request = page.waitForRequest("**/api/turn");
  const response = page.waitForResponse("**/api/turn");
  await choice.press("Enter");
  expect((await request).postDataJSON().edit).toEqual({
    op: "add",
    value: { group: "place_choice", name: "中正區", code: "63000050" },
  });
  expect((await (await response).json()).result.state.place).toBe(
    "near:63000050",
  );
  await expect(
    page.getByRole("heading", { name: "搜尋結果" }).last(),
  ).toBeFocused();
  await expect(
    page.getByRole("button", { name: "選擇臺北市中正區並重新搜尋" }),
  ).toHaveCount(0);
});

test("commits a township and lets the area control replace it with its county", async ({
  page,
}) => {
  await page.goto("/");
  await expect(input(page)).toBeEnabled();
  const township = page.waitForResponse("**/api/turn");
  await query(page, "只限臺北市大安區的地圖土壤樣本");
  expect(await (await township).json()).toMatchObject({
    result: {
      state: { place: "county:63000030" },
      search: { applied_conditions: { place: "county:63000030" } },
    },
  });
  await expect(
    latest(page).getByRole("button", { name: "移除條件：臺北市大安區" }),
  ).toBeVisible();
  await showFilters(page);
  await area(page).click();
  const county = panel(page).getByRole("combobox", { name: "選擇縣市" });
  await expect(county).toHaveValue("63000030");
  await expect(panel(page).getByRole("status")).toContainText("大安區");
  await county.selectOption("63000");
  const edit = page.waitForRequest("**/api/turn");
  await apply(page).click();
  expect((await edit).postDataJSON()).toMatchObject({
    edit: { op: "update", value: { group: "place", area: "county:63000" } },
  });
  await expect(
    latest(page).getByRole("button", { name: "移除條件：臺北市" }),
  ).toBeVisible();
});

test("keyboard previews coordinates, cancels changes, applies a county and clears it", async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/");
  await expect(input(page)).toBeEnabled();
  await query(page, "地圖土壤樣本");
  await expect(
    latest(page).getByRole("link", { name: "東京土壤樣本", exact: true }),
  ).toBeVisible();
  await showFilters(page);
  await pressEnter(area(page));
  await expect(panel(page)).toBeFocused();
  const requests: unknown[] = [];
  page.on("request", (request) => {
    if (new URL(request.url()).pathname === "/api/turn")
      requests.push(request.postDataJSON());
  });
  for (const [name, value] of Object.entries({
    西界經度: "139.5",
    南界緯度: "36.5",
    東界經度: "139",
    北界緯度: "36",
  }))
    await panel(page).getByRole("spinbutton", { name }).fill(value);
  const preview = panel(page).getByRole("button", { name: "預覽座標" });
  const north = panel(page).getByRole("spinbutton", { name: "北界緯度" });
  await north.focus();
  for (const event of [{ isComposing: true }, { keyCode: 229 }]) {
    await north.dispatchEvent("keydown", { key: "Enter", ...event });
    await expect(north).toBeFocused();
  }
  await north.press("Enter");
  const west = panel(page).getByRole("spinbutton", { name: "西界經度" });
  const south = panel(page).getByRole("spinbutton", { name: "南界緯度" });
  await expect(west).toBeFocused();
  await expect(west).toHaveAccessibleDescription(/西界經度須小於東界經度/);
  await expect(west).toHaveAttribute("aria-invalid", "true");
  await panel(page).getByRole("spinbutton", { name: "東界經度" }).fill("140");
  await preview.press("Enter");
  await expect(south).toBeFocused();
  await expect(south).toHaveAccessibleDescription("南界緯度須小於北界緯度。");
  await south.fill("35.5");
  await preview.press("Enter");
  await expect(panel(page).getByRole("status")).toContainText(
    "已選取範圍：地圖框選",
  );
  const selected = panel(page).getByRole("status");
  await expect(selected).toContainText("西界經度 139.5");
  await expect(selected).toContainText("南界緯度 35.5");
  await expect(selected).toContainText("東界經度 140");
  await expect(selected).toContainText("北界緯度 36");
  await expect(apply(page)).toBeEnabled();
  await west.fill("139.6");
  await expect(apply(page)).toBeDisabled();
  await preview.press("Enter");
  await expect(selected).toContainText("西界經度 139.6");
  await expect(apply(page)).toBeEnabled();
  await panel(page)
    .getByRole("button", { name: "取消", exact: true })
    .press("Enter");
  await expect(area(page)).toBeFocused();
  expect(requests).toEqual([]);

  await pressEnter(area(page));
  await expect(apply(page)).toBeDisabled();
  await panel(page)
    .getByRole("combobox", { name: "選擇縣市" })
    .selectOption({ label: "臺北市" });
  await pressEnter(apply(page));
  await expect(
    latest(page).getByText(/1 筆在這個縣市內，1 筆無法確認/),
  ).toBeVisible();
  await expect(
    latest(page).getByRole("link", { name: "臺北土壤樣本", exact: true }),
  ).toBeVisible();
  await expect(
    latest(page).getByRole("button", { name: "移除條件：臺北市" }),
  ).toBeVisible();
  expect(requests).toEqual([
    expect.objectContaining({
      edit: { op: "add", value: { group: "place", area: "county:63000" } },
    }),
  ]);
  await showFilters(page);
  await pressEnter(area(page));
  await panel(page).getByRole("spinbutton", { name: "東界經度" }).fill("122");
  await expect(apply(page)).toBeDisabled();
  await panel(page).getByRole("button", { name: "清除地區" }).press("Enter");
  await expect(
    panel(page).getByRole("combobox", { name: "選擇縣市" }),
  ).toBeFocused();
  await expect(
    latest(page).getByRole("button", { name: "移除條件：臺北市" }),
  ).toBeVisible();
  await pressEnter(apply(page));
  await expect(
    latest(page).getByRole("link", { name: "東京土壤樣本", exact: true }),
  ).toBeVisible();
  await expect(latest(page).locator(".turn-heading")).toBeFocused();
  expect(requests[1]).toMatchObject({
    edit: { op: "remove", id: expect.any(String) },
  });
});

for (const [device, viewport] of Object.entries({
  desktop: { width: 1280, height: 900 },
  mobile: { width: 390, height: 844 },
}))
  for (const colorScheme of ["light", "dark"] as const)
    test(`Area alignment in Chinese on ${device} in ${colorScheme}`, async ({
      page,
    }) => {
      await page.setViewportSize(viewport);
      await page.emulateMedia({ colorScheme, reducedMotion: "reduce" });
      const prefix = `test-results/ui-preview/area-zh-${device}-${colorScheme}`;
      await page.goto("/");
      await expect(input(page)).toBeEnabled();
      await page.screenshot({
        path: `${prefix}-home.png`,
        animations: "disabled",
      });
      await query(page, "北部的地圖土壤樣本");
      const card = latest(page)
        .getByRole("article")
        .filter({ hasText: "臺北土壤樣本" });
      await expect(card.locator(".card-facts")).toContainText(" · 臺北市");
      await expect(
        latest(page).getByRole("button", { name: "移除條件：北部" }),
      ).toBeVisible();
      await page.screenshot({
        path: `${prefix}-results.png`,
        animations: "disabled",
        fullPage: true,
      });
      await card.screenshot({
        path: `${prefix}-coverage.png`,
        animations: "disabled",
      });
      await showFilters(page);
      await area(page).click();
      await expect(map(page).locator(".map-selection").first()).toBeVisible();
      await expect(panel(page)).toHaveCSS(
        "width",
        await latest(page)
          .locator(".condition-tools")
          .evaluate((node) => getComputedStyle(node).width),
      );
      expect(
        await page.evaluate(() => document.documentElement.scrollWidth),
      ).toBeLessThanOrEqual(viewport.width);
      await expect(
        panel(page).getByRole("button", { name: "放大地圖" }),
      ).toHaveCSS("width", device === "mobile" ? "44px" : "30px");
      await panel(page).screenshot({
        path: `${prefix}-panel.png`,
        animations: "disabled",
      });
    });

const examples = [
  {
    lang: "zh-TW",
    button: /^2024 年臺北市的河川水質/,
    title: "臺北市河川水質監測紀錄",
    place: "prefer:63000",
    year: "2024",
  },
  { lang: "zh-TW", button: /^颱風路徑/, title: /資料集/ },
  {
    lang: "en",
    button: /^River water quality in Taipei City/,
    title: "臺北市河川水質監測紀錄",
    place: "prefer:63000",
    year: "2024",
  },
  { lang: "en", button: /^Typhoon tracks/, title: /資料集/ },
] as const;
for (const example of examples)
  test(`home example ${example.button} returns catalog fixture results`, async ({
    page,
  }) => {
    await page.goto(`/?lang=${example.lang}`);
    const field = page.locator(".composer textarea");
    await expect(field).toBeEnabled();
    await page.getByRole("button", { name: example.button }).click();
    const response = page.waitForResponse("**/api/turn");
    await field.press("Enter");
    await expect(
      latest(page).getByRole("link", { name: example.title }).first(),
    ).toBeVisible();
    if ("place" in example) {
      const { result } = await (await response).json();
      expect(result.state.place).toBe(example.place);
      expect(result.search.applied_conditions).toMatchObject({
        place: example.place,
        time: { start: `${example.year}-01-01`, end: `${example.year}-12-31` },
        formats: { include: ["CSV"] },
      });
    }
  });

for (const hasTouch of [false, true])
  test.describe(hasTouch ? "with a finger" : "with a mouse", () => {
    test.use({ hasTouch });

    test("two presses move the map without a drag", async ({ page }) => {
      await page.emulateMedia({ reducedMotion: "reduce" });
      await page.goto("/");
      await query(page, "北部的地圖土壤樣本");
      await pressEnter(area(page));
      const shape = map(page).locator(".map-selection").first();
      await expect(shape).toBeVisible();
      await map(page).scrollIntoViewIfNeeded();
      const { x, y, width, height } = (await map(page).boundingBox())!;
      const before = (await shape.boundingBox())!;
      const right = x + width * 0.75;
      const middle = y + height / 2;
      if (hasTouch)
        for (let taps = 0; taps < 2; taps++)
          await page.touchscreen.tap(right, middle);
      else await page.mouse.dblclick(right, middle);
      // It zooms in at this point. "Zoom out" then brings back the old scale.
      await expect
        .poll(async () => (await shape.boundingBox())!.height)
        .toBeGreaterThan(before.height + 20);
      await map(page).locator(".leaflet-control-zoom-out").click();
      await expect
        .poll(async () => (await shape.boundingBox())!.height)
        .toBeCloseTo(before.height, -1);
      const after = (await shape.boundingBox())!;
      expect(before.x - after.x).toBeGreaterThan(width * 0.1);
      expect(Math.abs(before.y - after.y)).toBeLessThan(5);
    });
  });
