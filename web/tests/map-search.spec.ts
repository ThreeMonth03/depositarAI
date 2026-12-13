import { expect, test } from "@playwright/test";
import type { Page } from "@playwright/test";

const map = (page: Page) =>
  page.getByRole("region", { name: "搜尋範圍地圖", exact: true });
const input = (page: Page) => page.getByRole("textbox", { name: "搜尋或追問" });
const latest = (page: Page) => page.locator(".message.assistant").last();
const boxButton = (page: Page) =>
  page.getByRole("button", { name: "框選範圍", exact: true });

async function query(page: Page, text: string) {
  await input(page).fill(text);
  await input(page).press("Enter");
}

test("requests the same-origin map bundle and basemap only on disclosure", async ({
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
    if (/\/(map-search-|basemap\.json-)/.test(url.pathname))
      mapAssets.push(url.pathname);
  });
  await page.goto("/");
  const trigger = page.getByRole("button", { name: "地圖範圍", exact: true });
  await expect(trigger).toBeEnabled();
  expect(mapAssets).toEqual([]);
  await trigger.click();
  await expect(boxButton(page)).toBeEnabled();
  await expect(
    map(page).locator(".leaflet-overlay-pane path:visible").first(),
  ).toBeVisible();
  expect(mapAssets).toEqual(
    expect.arrayContaining([
      expect.stringMatching(/\/map-search-.*\.js$/),
      expect.stringMatching(/\/map-search-.*\.css$/),
      expect.stringMatching(/\/basemap\.json-.*\.gz$/),
    ]),
  );
  expect(thirdParty).toEqual([]);
});

test("shows the text area, searches its adjusted box and keeps both result groups", async ({
  page,
  baseURL,
}) => {
  await page.setViewportSize({ width: 1280, height: 900 });
  const origin = new URL(baseURL!).origin;
  const thirdParty: string[] = [];
  let basemapRequests = 0;
  page.on("request", (request) => {
    const url = new URL(request.url());
    if (/^https?:$/.test(url.protocol) && url.origin !== origin)
      thirdParty.push(url.origin);
    if (/\/basemap\.json-.*\.gz$/.test(url.pathname)) basemapRequests++;
  });
  await page.goto("/");
  await expect(input(page)).toBeEnabled();
  expect(basemapRequests).toBe(0);
  await query(page, "北部的地圖土壤樣本");
  await expect(latest(page).getByText(/^已套用地區：北部/)).toBeVisible();
  await expect(map(page).locator(".map-selection").first()).toBeVisible();
  await expect(boxButton(page)).toBeEnabled();
  await boxButton(page).click();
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
    { steps: 10 },
  );
  await page.mouse.up();
  const trigger = page.getByRole("button", { name: "地圖範圍", exact: true });
  await trigger.click();
  await expect(page.getByText("下次搜尋地區：地圖框選")).toBeVisible();
  await expect(
    page.getByRole("button", { name: "清除地區：地圖框選" }),
  ).toBeVisible();
  await page.screenshot({
    path: "test-results/ui-preview/ux735-desktop-collapsed-map.png",
    fullPage: true,
    animations: "disabled",
  });
  await trigger.click();
  await query(page, "請繼續搜尋");
  await expect(
    latest(page).getByText(/框選範圍內 1 筆 · 位置未知 1 筆/),
  ).toBeVisible();
  await expect(
    latest(page).getByRole("link", { name: "臺北土壤樣本" }),
  ).toBeVisible();
  await expect(
    latest(page).getByRole("link", { name: "東京土壤樣本" }),
  ).toHaveCount(0);
  const unknown = latest(page).getByRole("link", {
    name: "未標示位置的土壤樣本",
  });
  await expect(unknown).toBeHidden();
  await latest(page).getByText("查看 1 筆沒有位置資訊的結果").press("Enter");
  await expect(unknown).toBeVisible();
  await query(page, "請繼續搜尋");
  await expect(
    latest(page).getByText(/框選範圍內 1 筆 · 位置未知 1 筆/),
  ).toBeVisible();
  await expect(map(page).locator(".map-selection")).toBeVisible();
  expect(thirdParty).toEqual([]);
  expect(basemapRequests).toBe(1);
  await page.screenshot({
    path: "test-results/ui-preview/map-box-desktop.png",
    fullPage: true,
    animations: "disabled",
  });
});

test("accepts keyboard coordinates worldwide and can switch to a county", async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/");
  const trigger = page.getByRole("button", { name: "地圖範圍", exact: true });
  await expect(trigger).toBeEnabled();
  await trigger.press("Enter");
  await expect(boxButton(page)).toBeEnabled();
  const draft = "地圖土壤樣本";
  await input(page).fill(draft);
  const requests: string[] = [];
  page.on("request", (request) => {
    const path = new URL(request.url()).pathname;
    if (path === "/api/session" || path === "/api/turn") requests.push(path);
  });
  for (const [name, value] of Object.entries({
    西界經度: "139.5",
    南界緯度: "36.5",
    東界經度: "139",
    北界緯度: "36",
  })) {
    await page.getByRole("spinbutton", { name }).fill(value);
  }
  await page.getByRole("spinbutton", { name: "北界緯度" }).press("Tab");
  await expect(page.getByRole("button", { name: "套用座標" })).toBeFocused();
  await page.keyboard.press("Enter");
  const west = page.getByRole("spinbutton", { name: "西界經度" });
  const south = page.getByRole("spinbutton", { name: "南界緯度" });
  await expect(west).toBeFocused();
  await expect(west).toHaveAccessibleDescription(/西界經度須小於東界經度/);
  await expect(west).toHaveAttribute("aria-invalid", "true");
  await page.getByRole("spinbutton", { name: "東界經度" }).fill("140");
  await page.getByRole("button", { name: "套用座標" }).press("Enter");
  await expect(south).toBeFocused();
  await expect(south).toHaveAccessibleDescription("南界緯度須小於北界緯度。");
  await page.screenshot({
    path: "test-results/ui-preview/ux735-mobile-coordinate-error.png",
    animations: "disabled",
  });
  await south.fill("35.5");
  await page.getByRole("button", { name: "套用座標" }).press("Enter");
  await expect(
    page.getByRole("status").filter({ hasText: "已選取範圍" }),
  ).toBeVisible();
  await expect(input(page)).toHaveValue(draft);
  expect(requests).toEqual([]);
  await input(page).press("Enter");
  await expect(
    latest(page).getByRole("link", { name: "東京土壤樣本" }),
  ).toBeVisible();
  await expect(
    latest(page).getByText(/框選範圍內 1 筆 · 位置未知 1 筆/),
  ).toBeVisible();
  const county = page.getByRole("combobox", { name: "選擇縣市" });
  await county.selectOption({ label: "臺北市" });
  await county.press("Tab");
  await expect(page.getByRole("button", { name: "套用縣市" })).toBeFocused();
  await page.keyboard.press("Enter");
  await trigger.press("Enter");
  await expect(page.getByText("下次搜尋地區：臺北市")).toBeVisible();
  const clear = page.getByRole("button", { name: "清除地區：臺北市" });
  await expect(clear).toBeVisible();
  await page.screenshot({
    path: "test-results/ui-preview/ux735-mobile-collapsed-map.png",
    fullPage: true,
    animations: "disabled",
  });
  await clear.press("Enter");
  await expect(page.getByText("下次搜尋地區：臺北市")).toHaveCount(0);
  await trigger.press("Enter");
  await county.selectOption({ label: "臺北市" });
  await page.getByRole("button", { name: "套用縣市" }).press("Enter");
  await query(page, "請繼續搜尋");
  await expect(
    latest(page).getByRole("link", { name: "臺北土壤樣本" }),
  ).toBeVisible();
  await expect(
    latest(page).getByText(/縣市範圍內 1 筆 · 位置未知 1 筆/),
  ).toBeVisible();
  await expect(map(page).locator(".map-selection")).toBeVisible();
  expect(
    await page.evaluate(() => document.documentElement.scrollWidth),
  ).toBeLessThanOrEqual(390);
  await page.screenshot({
    path: "test-results/ui-preview/map-box-mobile.png",
    fullPage: true,
    animations: "disabled",
  });
  await trigger.press("Enter");
  await clear.press("Enter");
  await expect(
    latest(page).getByRole("link", { name: "東京土壤樣本" }),
  ).toBeVisible();
});
