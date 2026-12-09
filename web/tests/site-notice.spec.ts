import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";
import { anonymousAccess } from "./access-fixture";

const notice = {
  start: "2030-01-15T13:00:00Z",
  end: "2030-01-15T14:00:00Z",
  kind: "scheduled",
  text: "<b>系統更新</b> " + "A".repeat(105),
};
const now = new Date("2030-01-15T12:00:00Z");

test.use({ timezoneId: "Asia/Taipei" });

for (const [device, viewport] of Object.entries({
  desktop: { width: 1280, height: 900 },
  mobile: { width: 390, height: 844 },
})) {
  for (const colorScheme of ["light", "dark"] as const) {
    test(`${device} ${colorScheme} shows a readable notice above the search box`, async ({
      page,
    }) => {
      await page.setViewportSize(viewport);
      await page.emulateMedia({ colorScheme });
      await page.clock.setFixedTime(now);
      await page.route("**/api/access", (route) =>
        route.fulfill({ json: { ...anonymousAccess, site_notice: notice } }),
      );
      await page.goto("/");
      const banner = page.getByRole("complementary", { name: "站台公告" });
      const input = page.getByRole("textbox", { name: "搜尋或追問" });
      await expect(banner).toContainText("預定維護");
      await expect(banner).toContainText(notice.text);
      await expect(banner.locator("b")).toHaveCount(0);
      await expect(banner.locator("time").first()).toContainText("21:00");
      await expect(banner.locator("time").last()).toContainText("22:00");
      await expect(banner).toHaveCSS(
        "border-left-color",
        colorScheme === "light" ? "rgb(20, 100, 72)" : "rgb(160, 223, 191)",
      );
      await expect(input).toBeInViewport({ ratio: 1 });
      expect(
        (await banner.boundingBox())!.y + (await banner.boundingBox())!.height,
      ).toBeLessThan((await input.boundingBox())!.y);
      expect(
        await page.evaluate(() => document.documentElement.scrollWidth),
      ).toBe(viewport.width);
      await input.click();
      expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
      await page.screenshot({
        path: `test-results/ui-preview/site-notice-${device}-${colorScheme}.png`,
        animations: "disabled",
      });
    });
  }
}

test("dismissal survives reload only in the same tab and for the same notice", async ({
  page,
  context,
}) => {
  const future = {
    ...notice,
    start: "2099-01-15T13:00:00Z",
    end: "2099-01-15T14:00:00Z",
  };
  let current = future;
  await context.route("**/api/access", (route) =>
    route.fulfill({ json: { ...anonymousAccess, site_notice: current } }),
  );
  await page.goto("/");
  const banner = page.getByRole("complementary", { name: "站台公告" });
  await banner.getByRole("button", { name: "關閉公告" }).click();
  await expect(banner).toHaveCount(0);
  const input = page.getByRole("textbox", { name: "搜尋或追問" });
  await expect(input).toBeFocused();
  await page.reload();
  await expect(input).toBeEnabled();
  await expect(banner).toHaveCount(0);

  const other = await context.newPage();
  await other.goto("/");
  await expect(
    other.getByRole("complementary", { name: "站台公告" }),
  ).toBeVisible();
  await other.close();

  current = { ...future, kind: "degraded" };
  await page.reload();
  await expect(banner).toContainText("服務降級");
});

test("expiry removes the banner from an open search page", async ({ page }) => {
  await page.clock.install({ time: now });
  await page.route("**/api/access", (route) =>
    route.fulfill({ json: { ...anonymousAccess, site_notice: notice } }),
  );
  await page.goto("/");
  const banner = page.getByRole("complementary", { name: "站台公告" });
  await expect(banner).toBeVisible();
  await page.clock.fastForward(2 * 60 * 60 * 1000);
  await expect(banner).toHaveCount(0);
  await expect(page.getByRole("textbox", { name: "搜尋或追問" })).toBeEnabled();
});
