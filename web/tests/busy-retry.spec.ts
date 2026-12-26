import type { Page, Route } from "@playwright/test";
import { expect, test } from "@playwright/test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import type { Session } from "../src/api/endpoints";
import type { Access } from "../src/api/endpoints";
import { ApiError } from "../src/api/errors";
import { retryWhileBusy, sendTurn } from "../src/api/turn";
import { useOverviews } from "../src/search/overview";
import {
  activeAlert,
  anonymousAccess,
  pauseClock,
  privateAccess,
} from "./access-fixture";

test("a charged busy turn needs a fresh decision", async () => {
  const original = globalThis.fetch;
  const calls: string[] = [];
  globalThis.fetch = async (_, options) => {
    calls.push(options!.method!);
    return Response.json(
      { error: { code: "busy" } },
      {
        status: 429,
        headers: { "X-Depositar-Turn-Charged": "1", "Retry-After": "1" },
      },
    );
  };
  try {
    const request = sendTurn(
      {
        query: "water",
        top_k: 10,
        version: 0,
        timezone: "UTC",
        attempt: "a".repeat(32),
      },
      "session",
      () => true,
      () => {},
    );
    await expect(request).rejects.toMatchObject({ code: "busy" });
    expect(calls).toEqual(["POST"]);
  } finally {
    globalThis.fetch = original;
  }
});

test("a busy search respects the full retry hint", async () => {
  const controller = new AbortController();
  const waits: number[] = [];
  const pending = retryWhileBusy(
    () => Promise.reject(new ApiError(429, "busy", 30)),
    () => true,
    3,
    (wait) => {
      if (wait) waits.push(wait.seconds);
      controller.abort();
    },
    undefined,
    undefined,
    controller.signal,
  );
  await expect(pending).rejects.toMatchObject({ name: "AbortError" });
  expect(waits).toEqual([30]);
});

test("a reset during the wait prevents the next POST", async () => {
  let current = true;
  let posts = 0;
  const result = await retryWhileBusy(
    async () => {
      posts++;
      throw new ApiError(429, "busy", 1);
    },
    () => current,
    1,
    (wait) => {
      if (wait) current = false;
    },
  );
  expect(result).toBeNull();
  expect(posts).toBe(1);
});

// Only an uncharged busy reply permits an automatic retry in every mode.
function useAccess(page: Page, access: Access) {
  return page.route("**/api/access", (route) =>
    route.fulfill({ json: access }),
  );
}

async function submit(page: Page, query: string) {
  await page.getByRole("textbox", { name: "搜尋或追問" }).fill(query);
  await page.getByRole("button", { name: "送出搜尋" }).click();
}

function busy(route: Route, code = "busy", seconds = 1) {
  return route.fulfill({
    status: 429,
    headers: { "Retry-After": String(seconds) },
    contentType: "application/json",
    body: JSON.stringify({ error: { code } }),
  });
}

async function exhaustRetries(page: Page) {
  for (let attempt = 1; attempt <= 3; attempt++) {
    const hint = page.locator(".progress-hint");
    await expect(hint).toContainText(new RegExp(`${attempt}(?:／| of )3`));
    // The one-second hint has up to 250 ms of jitter.
    await page.clock.runFor(1250);
  }
}

test("private mode: a busy search waits and retries with a fresh attempt", async ({
  page,
}) => {
  await page.addInitScript(() => {
    Math.random = () => 0.8;
  });
  const bodies: unknown[] = [];
  const attempts: string[] = [];
  const sent: number[] = [];
  let release = () => {};
  const hold = new Promise<void>((resolve) => {
    release = resolve;
  });
  await useAccess(page, privateAccess);
  await page.route("**/api/turn", async (route) => {
    sent.push(performance.now());
    bodies.push(route.request().postDataJSON());
    attempts.push(route.request().headers()["x-search-turn"]);
    if (bodies.length === 1) return busy(route, "busy", 2);
    await hold;
    return route.continue();
  });
  await page.goto("/");
  await submit(page, "氣候");
  await expect(page.locator(".turn-announcement")).toContainText(
    "搜尋服務忙碌",
  );
  await expect(page.locator(".progress-hint")).toContainText(
    "約 2 秒後自動重試（第 1／3 次），不需要重新送出。",
  );
  const box = page.getByRole("textbox", { name: "搜尋或追問" });
  await box.fill("只要 CSV");
  await expect(page.locator(".composer button")).toBeDisabled();
  await box.press("Enter");
  await expect(page.locator(".turn-announcement")).toContainText(
    "約 2 秒後自動重試",
  );
  await page.screenshot({
    path: "test-results/busy-waiting.png",
    fullPage: true,
  });
  await expect(page.locator(".turn-announcement")).toContainText(
    "正在處理你的搜尋",
  );
  await expect(box).toHaveValue("只要 CSV");
  release();
  await expect(page.locator(".results")).toHaveCount(1);
  await expect(box).toHaveValue("只要 CSV");
  await expect(activeAlert(page)).toHaveCount(0);
  await expect(page.locator(".message.user")).toHaveCount(1);
  expect(bodies).toHaveLength(2);
  expect(bodies[1]).toEqual(bodies[0]);
  expect(attempts[0]).toMatch(/^v2:0:[a-f0-9]{32}$/);
  expect(attempts[1]).toMatch(/^v2:0:[a-f0-9]{32}$/);
  expect(attempts[1]).not.toBe(attempts[0]);
  expect(sent[1] - sent[0]).toBeGreaterThanOrEqual(2_350);
});

for (const [name, access] of [["guest", anonymousAccess]] as const) {
  test(`public ${name}: a busy search waits and retries by itself`, async ({
    page,
  }) => {
    const bodies: unknown[] = [];
    await useAccess(page, access);
    await page.route("**/api/turn", (route) => {
      bodies.push(route.request().postDataJSON());
      return bodies.length === 1 ? busy(route, "busy", 2) : route.continue();
    });
    await page.goto("/");
    await submit(page, "氣候");
    await expect(page.locator(".turn-announcement")).toContainText(
      "搜尋服務忙碌",
    );
    await expect(page.locator(".progress-hint")).toContainText(
      "約 2 秒後自動重試（第 1／3 次），不需要重新送出。",
    );
    await page.screenshot({
      path: `test-results/busy-public-${access.principal.kind}.png`,
      fullPage: true,
    });
    await expect(page.locator(".results")).toHaveCount(1);
    await expect(activeAlert(page)).toHaveCount(0);
    await expect(page.locator(".message.user")).toHaveCount(1);
    expect(bodies).toHaveLength(2);
    expect(bodies[1]).toEqual(bodies[0]);
  });

  test(`public ${name}: a search that stays busy stops retrying and leaves the choice to the user`, async ({
    page,
  }) => {
    const bodies: unknown[] = [];
    await pauseClock(page);
    await useAccess(page, access);
    await page.route("**/api/turn", (route) => {
      bodies.push(route.request().postDataJSON());
      return bodies.length <= 4 ? busy(route) : route.continue();
    });
    await page.goto("/");
    await submit(page, "氣候");
    await exhaustRetries(page);
    const alert = page.locator(".state-notice");
    await expect(alert).toContainText("服務正在處理其他搜尋", {
      timeout: 15_000,
    });
    await expect(alert).toHaveCSS("border-left-color", "rgb(138, 48, 39)");
    // The first attempt plus three automatic retries, then nothing more.
    expect(bodies).toHaveLength(4);
    await expect(alert).not.toContainText("額度");
    await expect(alert.locator(".retry-countdown")).toBeVisible();
    await page.clock.runFor(1000);
    await expect(alert.locator(".retry-countdown")).toHaveText(
      "現在可以按「重試這次搜尋」。",
    );
    await page.clock.runFor(1250);
    expect(bodies).toHaveLength(4);
    await alert.getByRole("button", { name: "重試這次搜尋" }).click();
    await expect(page.locator(".results")).toHaveCount(1);
    await expect(activeAlert(page)).toHaveCount(0);
    await expect(page.locator(".message.user")).toHaveCount(1);
    expect(bodies).toHaveLength(5);
    for (const body of bodies) expect(body).toEqual(bodies[0]);
  });
}

for (const code of ["session_busy", "rate_limited", "quota_exceeded"])
  test(`${code} is not retried automatically`, async ({ page }) => {
    let calls = 0;
    await pauseClock(page);
    await useAccess(page, privateAccess);
    await page.route("**/api/turn", (route) => {
      calls++;
      return busy(route, code);
    });
    await page.goto("/");
    await submit(page, "氣候");
    await expect(activeAlert(page)).toBeVisible();
    await page.clock.runFor(60_000);
    expect(calls).toBe(1);
  });

test("the entry holds manual retry without announcing each tick", async ({
  page,
}) => {
  const start = new Date("2026-11-12T12:00:00Z");
  await page.clock.install({ time: start });
  await page.clock.pauseAt(new Date("2026-11-12T12:00:01Z"));
  await useAccess(page, privateAccess);
  let calls = 0;
  await page.route("**/api/turn", (route) =>
    ++calls === 1 ? busy(route, "rate_limited", 5) : route.continue(),
  );
  await page.goto("/");
  const region = page.getByRole("alert");
  await expect(region).toBeEmpty();
  const original = await region.elementHandle();
  await submit(page, "氣候");
  const alert = page.locator(".state-notice");
  const button = alert.getByRole("button", { name: "重試這次搜尋" });
  await expect(button).toBeDisabled();
  const countdown = alert.locator(".retry-countdown");
  const live = alert.locator('[aria-live="polite"]');
  await expect(live).toBeEmpty();
  await expect(countdown).toHaveAttribute("aria-hidden", "true");
  await expect(region).not.toBeEmpty();
  await expect(region.getByRole("button")).toHaveCount(0);
  await expect(region.locator(".retry-countdown")).toHaveCount(0);
  expect(await region.evaluate((node, old) => node === old, original)).toBe(
    true,
  );
  await page.clock.runFor(4_500);
  await expect(live).toBeEmpty();
  await expect(button).toBeDisabled();
  expect(calls).toBe(1);
  await page.clock.runFor(500);
  await expect(live).toHaveText("現在可以按「重試這次搜尋」。");
  await expect(button).toBeEnabled();
  await button.press("Enter");
  await expect(page.locator(".results")).toHaveCount(1);
  expect(calls).toBe(2);
});

test("jitter preserves a busy retry that fits the remaining budget", async ({
  page,
}) => {
  await page.clock.install({ time: new Date("2026-11-12T12:00:00Z") });
  await page.clock.pauseAt(new Date("2026-11-12T12:00:01Z"));
  await page.addInitScript(() => {
    Math.random = () => 0.8;
  });
  await useAccess(page, privateAccess);
  let posts = 0;
  await page.route("**/api/turn", async (route) => {
    if (++posts > 1) return route.continue();
    await page.clock.fastForward(58_850);
    return busy(route);
  });
  await page.goto("/");
  await submit(page, "氣候");
  await expect(page.locator(".turn-announcement")).toContainText(
    "搜尋服務忙碌",
  );
  await page.clock.runFor(1_149);
  await expect(page.locator(".results")).toHaveCount(1);
  expect(posts).toBe(2);
});

for (const locale of ["zh-TW", "en-US"])
  test.describe(locale, () => {
    test.use({ locale });

    test("the countdown names the button below it", async ({ page }) => {
      await pauseClock(page);
      let calls = 0;
      // The page sends again three times. Then the countdown takes longer.
      await page.route("**/api/turn", (route) =>
        busy(route, "busy", ++calls > 3 ? 5 : 1),
      );
      await page.goto("/");
      const box = page.getByRole("textbox");
      await box.fill("氣候");
      await expect(page.getByRole("search").getByRole("button")).toBeEnabled();
      await box.press("Enter");
      await exhaustRetries(page);
      await expect.poll(() => calls).toBe(4);
      const alert = page.locator(".state-notice");
      const button = alert.getByRole("button");
      await expect(button).toBeVisible({ timeout: 15_000 });
      const label = await button.innerText();
      const countdown = alert.locator(".retry-countdown");
      await expect(button).toBeDisabled();
      const counting = await countdown.innerText();
      expect(counting).toMatch(/\d/);
      expect(counting).toContain(label);
      await page.clock.runFor(5000);
      await expect(button).toBeEnabled();
      await expect(countdown).not.toHaveText(/\d/, { timeout: 10_000 });
      await expect(countdown).toContainText(label);
    });
  });

const summaryReply = {
  version: 1,
  overview: {
    status: "ok",
    sentences: [{ text: "颱風路徑", sources: [1] }],
  },
};

for (const [reason, headers, expected] of [
  ["uncharged", { "Retry-After": "0" }, "ready"],
  ["charged", { "X-Depositar-Turn-Charged": "1" }, "failed"],
  ["long wait", { "Retry-After": "60" }, "failed"],
] as const) {
  test(`a summary handles a 503 with ${reason} within its original budget`, async () => {
    const original = globalThis.fetch;
    const calls: string[] = [];
    globalThis.fetch = async (_, init) => {
      calls.push(String(init?.body));
      return calls.length === 1
        ? Response.json(
            { error: { code: "service_unavailable" } },
            { status: 503, headers },
          )
        : Response.json(summaryReply);
    };
    try {
      const finished = Promise.withResolvers<string>();
      function Summary() {
        const overviews = useOverviews(
          () => true,
          (_, view) => {
            if (view && view.state !== "loading") finished.resolve(view.state);
          },
        );
        overviews.request(
          "reply",
          {
            session: {
              token: "session",
              version: 1,
              expires_in: 1800,
              max_turns: 20,
            } satisfies Session,
            version: 1,
            cited: 2,
          },
          false,
        );
        return null;
      }
      renderToStaticMarkup(createElement(Summary));
      expect(await finished.promise).toBe(expected);
      expect(calls).toEqual(
        expected === "ready" ? [calls[0], calls[0]] : [calls[0]],
      );
    } finally {
      globalThis.fetch = original;
    }
  });
}
