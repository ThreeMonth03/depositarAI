import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";

import type {
  PublicSession,
  PublicTurnReply,
} from "../src/generated/public-types";
import { anonymousAccess, privateAccess } from "./access-fixture";

const chapters = [
  "使用方式",
  "條件與格式",
  "使用限制",
  "資料與隱私",
  "協助改進搜尋",
];
const allowance = "訪客每 2 小時最多可搜尋 173 次。";
const accessWithAllowance = {
  ...anonymousAccess,
  limits: { turns: 173, window_seconds: 7200 },
};

test("the help link and browser Back restore the live search, draft, and scroll", async ({
  page,
}) => {
  const answer = "測試搜尋回覆";
  const documentPaths: string[] = [];
  page.on("request", (request) => {
    if (request.isNavigationRequest())
      documentPaths.push(new URL(request.url()).pathname);
  });
  await page.route("**/api/access", (route) =>
    route.fulfill({ json: privateAccess }),
  );
  await page.route("**/api/session", (route) =>
    route.fulfill({
      json: {
        token: "search-help-fixture",
        version: 0,
        expires_in: 1800,
        max_turns: 20,
      } satisfies PublicSession,
    }),
  );
  await page.route("**/api/turn", (route) =>
    route.fulfill({
      json: {
        version: 1,
        context_used: { reference_date: "2026-10-14", timezone: "Asia/Taipei" },
        result: {
          status: "rejected",
          message: { text: answer.repeat(220) },
          state: { topic: "", time: null, formats: null },
          timing_ms: {},
          search: null,
        },
      } satisfies PublicTurnReply,
    }),
  );
  await page.setViewportSize({ width: 1100, height: 650 });
  await page.goto("/");
  const input = page.getByRole("textbox", { name: "搜尋或追問" });
  const link = page
    .getByRole("banner")
    .getByRole("link", { name: "說明", exact: true });
  await expect(
    page.locator("header summary").filter({ hasText: /^說明$/ }),
  ).toHaveCount(0);
  await input.fill("河川水質");
  await page.getByRole("button", { name: "送出搜尋" }).click();
  await expect(page.locator(".assistant")).toContainText(answer);
  const draft = "草稿：只要 CSV";
  await input.fill(draft);

  for (const returnBy of ["link", "history"]) {
    const saved = await link.evaluate((element) => {
      window.scrollTo(0, 240);
      element.focus({ preventScroll: true });
      return window.scrollY;
    });
    expect(saved).toBeGreaterThan(100);
    await page.keyboard.press("Enter");
    await expect(page).toHaveURL(/\/help$/);
    await expect(page.getByRole("heading", { level: 1 })).toBeFocused();
    await expect(input).toHaveCount(0);
    await expect(page.getByText("河川水質", { exact: true })).toBeHidden();
    await page.getByRole("link", { name: "條件與格式", exact: true }).click();
    await expect(
      page.getByRole("region", { name: "條件與格式" }),
    ).toContainText("2026-10-14");
    await page
      .getByRole("navigation")
      .getByRole("link", { name: "資料與隱私", exact: true })
      .click();
    await expect(page).toHaveURL("/help#privacy");
    if (returnBy === "link")
      await page.getByRole("link", { name: "返回搜尋" }).click();
    else {
      await page.goBack();
      await expect(page).toHaveURL("/help#conditions");
      await page.goBack();
      await expect(page).toHaveURL("/help");
      await page.goBack();
    }
    await expect(page).toHaveURL(/\/$/);
    await expect(page.locator(".user")).toContainText("河川水質");
    await expect(page.locator(".assistant")).toContainText(answer);
    await expect(input).toHaveValue(draft);
    await expect(link).toBeFocused();
    expect(await page.evaluate(() => window.scrollY)).toBe(saved);
  }
  expect(documentPaths).toEqual(["/"]);
});

test("direct help navigation serves the app while unknown and hidden routes stay 404", async ({
  page,
  request,
}) => {
  await page.route("**/api/access", (route) =>
    route.fulfill({ json: privateAccess }),
  );
  const response = await page.goto("/help#privacy");
  expect(response?.status()).toBe(200);
  expect(response?.headers()["cache-control"]).toBe("no-store");
  await expect(page).toHaveTitle("說明 | depositar AI");
  await expect(page.getByRole("heading", { level: 2 })).toHaveText([
    "資料與隱私",
  ]);
  await expect(page.getByRole("heading", { name: "資料與隱私" })).toBeFocused();
  await expect(
    page.getByRole("navigation").getByRole("link", { name: "資料與隱私" }),
  ).toHaveAttribute("aria-current", "location");
  await expect(page.getByText(/訪客.*最多/)).toHaveCount(0);
  expect((await request.head("/help")).status()).toBe(200);
  expect((await request.post("/help")).status()).toBe(405);
  for (const path of [
    "/help/missing",
    "/missing-help",
    "/help/.hidden",
    "/.hidden",
  ])
    expect((await request.get(path)).status()).toBe(404);
  await page.getByRole("link", { name: "返回搜尋" }).click();
  await expect(page).toHaveURL(/\/$/);
  await expect(page.getByRole("textbox", { name: "搜尋或追問" })).toBeEnabled();
});

test("help chapters and the expanded record panel keep Chinese text together", async ({
  page,
}) => {
  const tracePolicy = {
    available: true,
    notice_version: "search-trace-v3",
    retention_days: 3,
  };
  // innerText uses newlines to separate blocks such as headings and paragraphs.
  const unwantedSpace =
    /[、，。；：！？][^\S\r\n]|\p{Script=Han}[^\S\r\n]+\p{Script=Han}/u;
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.route("**/api/access", (route) =>
    route.fulfill({ json: accessWithAllowance }),
  );
  await page.goto("/help");
  const nav = page.getByRole("navigation", { name: "說明章節" });
  for (const chapter of chapters) {
    await nav.getByRole("link", { name: chapter, exact: true }).click();
    const section = page.getByRole("region", { name: chapter, exact: true });
    expect.soft(await section.innerText(), chapter).not.toMatch(unwantedSpace);
  }
  await nav.getByRole("link", { name: "使用方式", exact: true }).click();
  const usage = await page
    .getByRole("region", { name: "使用方式" })
    .innerText();
  expect(usage).toContain("AI 摘要");
  expect(usage).toContain("2022 年");

  await page.unroute("**/api/access");
  await page.route("**/api/access", (route) =>
    route.fulfill({ json: { ...privateAccess, trace_policy: tracePolicy } }),
  );
  await page.goto("/");
  await page.locator(".trace-choice > summary").click();
  const panel = page.locator(".trace-choice[open] .header-panel");
  expect(await panel.innerText()).not.toMatch(unwantedSpace);
});

for (const [device, viewport] of [
  ["desktop", { width: 1440, height: 900 }],
  ["mobile", { width: 390, height: 844 }],
] as const) {
  for (const colorScheme of ["light", "dark"] as const) {
    test(`help chapters, guest allowance, and axe on ${device} in ${colorScheme}`, async ({
      page,
    }) => {
      await page.setViewportSize(viewport);
      await page.emulateMedia({ colorScheme, reducedMotion: "reduce" });
      await page.route("**/api/access", (route) =>
        route.fulfill({ json: accessWithAllowance }),
      );
      await page.goto("/");
      await expect(
        page.getByRole("textbox", { name: "搜尋或追問" }),
      ).toBeEnabled();
      await expect(page.getByText(allowance)).toHaveCount(0);
      const link = page
        .getByRole("banner")
        .getByRole("link", { name: "說明", exact: true });
      await link.focus();
      await page.keyboard.press("Enter");

      const heading = page.getByRole("heading", { name: "說明", exact: true });
      await expect(heading).toBeFocused();
      const nav = page.getByRole("navigation", { name: "說明章節" });
      await expect(nav.getByRole("link")).toHaveText(chapters);
      const current = nav.locator('[aria-current="location"]');
      await expect(current).toHaveText("使用方式");
      await expect(current).toHaveCSS("box-shadow", /inset/);
      await expect(page.getByRole("heading", { level: 2 })).toHaveText(
        device === "desktop" ? [chapters[0]] : chapters,
      );
      const limits = page.getByRole("region", { name: "使用限制" });
      if (device === "desktop")
        await expect(page.getByText(allowance)).toBeHidden();
      await page.keyboard.press("Tab");
      await expect(nav.getByRole("link", { name: "使用方式" })).toBeFocused();
      await page.keyboard.press("Tab");
      await page.keyboard.press("Tab");
      const limitsLink = nav.getByRole("link", { name: "使用限制" });
      await expect(limitsLink).toBeFocused();
      await expect(limitsLink).toHaveCSS("outline-style", "solid");
      await page.keyboard.press("Enter");
      await expect(page).toHaveURL("/help#limits");
      await expect(current).toHaveText("使用限制");
      await expect(page.getByRole("heading", { level: 2 })).toHaveText(
        device === "desktop" ? ["使用限制"] : chapters,
      );
      if (device === "mobile")
        await expect(limits.getByRole("heading")).toBeFocused();
      await expect(limits.getByText(allowance)).toBeVisible();
      await expect(page.getByText(allowance)).toHaveCount(1);
      expect(
        await page.evaluate(() => document.documentElement.scrollWidth),
      ).toBe(viewport.width);
      const audit = await new AxeBuilder({ page }).analyze();
      expect(
        audit.violations.map(({ id, nodes }) => ({
          id,
          targets: nodes.map(({ target }) => target),
        })),
      ).toEqual([]);

      await limitsLink.blur();
      await limits.getByRole("heading").blur();
      if (device === "desktop") {
        const usageLink = nav.getByRole("link", { name: "使用方式" });
        await usageLink.click();
        await usageLink.blur();
        await expect(current).toHaveText("使用方式");
      } else {
        expect(
          await nav.evaluate(
            (element) => element.scrollWidth > element.clientWidth,
          ),
        ).toBe(true);
        await nav.evaluate((element) => element.scrollTo(0, 0));
        await page.evaluate(() => window.scrollTo(0, 0));
        await expect(current).toHaveText("使用方式");
      }
      await page.screenshot({
        path: `test-results/ui-preview/help-${device}-${colorScheme}.png`,
        fullPage: true,
      });
      await page.getByRole("link", { name: "返回搜尋" }).click();
      await expect(link).toBeFocused();
      await expect(page.getByText(allowance)).toHaveCount(0);
    });
  }
}

test("desktop chapter links change the card in place and follow browser history", async ({
  page,
}) => {
  await page.setViewportSize({ width: 673, height: 480 });
  await page.route("**/api/access", (route) =>
    route.fulfill({ json: accessWithAllowance }),
  );
  await page.goto("/help");
  const nav = page.getByRole("navigation", { name: "說明章節" });
  const card = page.getByRole("main").getByRole("region");
  const current = nav.locator('[aria-current="location"]');
  await expect(card).toHaveCount(1);
  await expect(card).toHaveAccessibleName("使用方式");
  const cardBounds = await card.boundingBox();
  const navBounds = await nav.boundingBox();
  for (const [title, hash] of [
    ["條件與格式", "conditions"],
    ["資料與隱私", "privacy"],
  ]) {
    await nav.getByRole("link", { name: title }).click();
    await expect(page).toHaveURL(`/help#${hash}`);
    await expect(card).toHaveAccessibleName(title);
    await expect(current).toHaveText(title);
    expect(await card.boundingBox()).toEqual(cardBounds);
    expect(await nav.boundingBox()).toEqual(navBounds);
  }
  await page.goBack();
  await expect(page).toHaveURL("/help#conditions");
  await expect(card).toHaveAccessibleName("條件與格式");
  await expect(current).toHaveText("條件與格式");
  await page.goBack();
  await expect(page).toHaveURL("/help");
  await expect(card).toHaveAccessibleName("使用方式");
  await expect(current).toHaveText("使用方式");
  await page.goForward();
  await expect(card).toHaveAccessibleName("條件與格式");
});

test("chapter navigation tracks the visible section when scrolling from a deep link", async ({
  page,
}) => {
  await page.setViewportSize({ width: 672, height: 480 });
  await page.route("**/api/access", (route) =>
    route.fulfill({ json: privateAccess }),
  );
  await page.goto("/help#privacy");
  const nav = page.getByRole("navigation", { name: "說明章節" });
  const current = nav.locator('[aria-current="location"]');
  await expect(page.getByRole("heading", { level: 2 })).toHaveText(chapters);
  await expect(current).toHaveText("資料與隱私");
  await page.evaluate(() => window.scrollTo(0, 0));
  await expect(current).toHaveText("使用方式");
  await page
    .getByRole("heading", { name: "條件與格式" })
    .evaluate((heading) =>
      window.scrollBy(0, heading.getBoundingClientRect().top - 125),
    );
  await expect(current).toHaveText("條件與格式");
  const saved = await page.evaluate(() => window.scrollY);
  await nav.getByRole("link", { name: "協助改進搜尋" }).click();
  await expect(page).toHaveURL("/help#test-records");
  await expect(current).toHaveText("協助改進搜尋");
  const target = page.getByRole("heading", { name: "協助改進搜尋" });
  await expect(target).toBeFocused();
  await expect(target).toBeInViewport();
  expect(await page.evaluate(() => window.scrollY)).toBeGreaterThan(saved);
  await page.evaluate(() => window.scrollTo(0, 0));
  await expect(current).toHaveText("使用方式");
  await page.setViewportSize({ width: 673, height: 480 });
  await expect(page.getByRole("heading", { level: 2 })).toHaveText([
    "協助改進搜尋",
  ]);
  await expect(current).toHaveText("協助改進搜尋");
});

for (const [seconds, time] of [
  [60, "1 分鐘"],
  [61, "61 秒"],
] as const) {
  test(`the guest allowance uses the configured ${time} window`, async ({
    page,
  }) => {
    await page.route("**/api/access", (route) =>
      route.fulfill({
        json: {
          ...anonymousAccess,
          limits: { turns: 9, window_seconds: seconds },
        },
      }),
    );
    await page.goto("/help#limits");
    await expect(page.getByRole("region", { name: "使用限制" })).toContainText(
      `訪客每 ${time}最多可搜尋 9 次。`,
    );
  });
}
