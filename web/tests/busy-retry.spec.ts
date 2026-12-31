import { expect, test } from "@playwright/test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { retryWhileBusy } from "../src/api/busy-retry";
import type { Session } from "../src/api/endpoints";
import { ApiError } from "../src/api/errors";
import { sendTurn } from "../src/api/turn";
import { getMessages, localize } from "../src/locale";
import { useOverviews } from "../src/search/overview";
import {
  activeAlert,
  anonymousAccess,
  catalogAccess,
  exhaustRetries,
  newSession,
  pauseClock,
  privateAccess,
  rejectedReply,
} from "./access-fixture";
import { ask, composerReady, newSearch, submit } from "./ask";
import { paletteColor } from "./color-contrast";
import { busy, sendAccess, serveAccess } from "./fixture-replies";
import { observeRequests } from "./late-reply";

test("a classroom shares the entry without retrying in lockstep", async () => {
  const original = { now: performance.now, random: Math.random, setTimeout };
  let now = 0;
  const timers: { at: number; fire: () => void }[] = [];
  performance.now = () => now;
  globalThis.setTimeout = ((fire: () => void, delay: number) => {
    timers.push({ at: now + delay, fire });
  }) as typeof setTimeout;
  try {
    for (let seed = 1; seed <= 32; seed++) {
      now = 0;
      const streams = Array.from({ length: 30 }, (_, i) =>
        Math.imul(seed * 30 + i, 0x9e3779b9),
      );
      const slots = new Map<number, number>();
      const times = new Set<number>();
      const pages = Array.from({ length: 30 }, async (_, page) => {
        let calls = 0;
        let last = -1000;
        return retryWhileBusy(
          async () => {
            Math.random = () => {
              let x = streams[page];
              x ^= x << 13;
              x ^= x >>> 17;
              x ^= x << 5;
              streams[page] = x;
              return (x >>> 0) / 2 ** 32;
            };
            expect(now - last).toBeGreaterThanOrEqual(1000);
            last = now;
            if (calls++) {
              expect(times.has(now)).toBe(false);
              times.add(now);
            }
            expect(calls).toBeLessThanOrEqual(4);
            const second = Math.floor(now / 1000);
            const used = slots.get(second) ?? 0;
            if (used >= (second === 0 ? 7 : 2))
              throw new ApiError(429, "rate_limited", 1);
            slots.set(second, used + 1);
            return page;
          },
          { isCurrent: () => true },
        );
      });
      await Promise.resolve();
      while (timers.length) {
        timers.sort((a, b) => a.at - b.at);
        const next = timers.shift()!;
        now = next.at;
        next.fire();
        await Promise.resolve();
        await Promise.resolve();
      }
      expect(await Promise.all(pages)).toEqual(pages.map((_, i) => i));
    }
  } finally {
    performance.now = original.now;
    Math.random = original.random;
    globalThis.setTimeout = original.setTimeout;
  }
});

test("mixed refusals share the budget and grow the spread", async () => {
  const original = { now: performance.now, random: Math.random, setTimeout };
  let now = 0;
  performance.now = () => now;
  Math.random = () => 0.5;
  const waits: number[] = [];
  globalThis.setTimeout = ((fire: () => void, delay: number) => {
    now += delay;
    waits.push(delay);
    queueMicrotask(fire);
  }) as typeof setTimeout;
  try {
    const pending = retryWhileBusy(
      async () => {
        const code = waits.length === 1 ? "busy" : "rate_limited";
        throw new ApiError(429, code, 1);
      },
      { isCurrent: () => true, budgetMs: 180_000 },
    );
    await expect(pending).rejects.toMatchObject({ code: "rate_limited" });
    expect(waits).toHaveLength(3);
    expect(waits[2]).toBeGreaterThan(waits[0]);
    expect(waits[1]).toBeGreaterThanOrEqual(1000);
    now = 0;
    waits.length = 0;
    const limited = retryWhileBusy(
      async () => {
        throw new ApiError(429, waits.length ? "busy" : "rate_limited", 1);
      },
      { isCurrent: () => true, budgetMs: 2000 },
    );
    await expect(limited).rejects.toMatchObject({ code: "busy" });
    expect(waits).toHaveLength(1);
  } finally {
    performance.now = original.now;
    Math.random = original.random;
    globalThis.setTimeout = original.setTimeout;
  }
});

for (const code of ["busy", "rate_limited"])
  test(`a charged ${code} turn needs a fresh decision`, async () => {
    const original = globalThis.fetch;
    const calls: string[] = [];
    globalThis.fetch = async (_, options) => {
      calls.push(options!.method!);
      return Response.json(
        { error: { code } },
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
      await expect(request).rejects.toMatchObject({ code });
      expect(calls).toEqual(["POST"]);
    } finally {
      globalThis.fetch = original;
    }
  });

test("cancelling a hidden retry removes its listener", async () => {
  const controller = new AbortController();
  const tab = Object.assign(new EventTarget(), { hidden: true });
  const added = Promise.withResolvers<void>();
  const add = tab.addEventListener.bind(tab);
  const remove = tab.removeEventListener.bind(tab);
  let listeners = 0;
  tab.addEventListener = (...args) => {
    add(...args);
    listeners++;
    added.resolve();
  };
  tab.removeEventListener = (...args) => {
    remove(...args);
    listeners--;
  };
  Object.defineProperty(globalThis, "document", {
    value: tab,
    configurable: true,
  });
  const random = Math.random;
  Math.random = () => 0;
  try {
    const pending = retryWhileBusy(
      () => Promise.reject(new ApiError(429, "rate_limited", 0)),
      { isCurrent: () => true, signal: controller.signal },
    );
    await added.promise;
    controller.abort();
    await expect(pending).rejects.toMatchObject({ name: "AbortError" });
    expect(listeners).toBe(0);
  } finally {
    Math.random = random;
    Reflect.deleteProperty(globalThis, "document");
  }
});

test("a retry that would use the whole budget never starts", async () => {
  const clock = performance.now;
  const waits: unknown[] = [];
  performance.now = () => 0;
  try {
    const refusal = new ApiError(429, "busy", 1);
    const pending = retryWhileBusy(() => Promise.reject(refusal), {
      isCurrent: () => true,
      onWait: (wait) => waits.push(wait),
      attempts: 1,
      budgetMs: 1000,
    });
    await expect(pending).rejects.toBe(refusal);
    expect(waits).toEqual([]);
  } finally {
    performance.now = clock;
  }
});

test("a busy search respects the full retry hint", async () => {
  const controller = new AbortController();
  const waits: number[] = [];
  const pending = retryWhileBusy(
    () => Promise.reject(new ApiError(429, "busy", 30)),
    {
      isCurrent: () => true,
      onWait(wait) {
        if (wait) waits.push(wait.seconds);
        controller.abort();
      },
      signal: controller.signal,
    },
  );
  await expect(pending).rejects.toMatchObject({ name: "AbortError" });
  expect(waits[0]).toBeGreaterThanOrEqual(30);
});

for (const hint of ["60", "601"]) {
  test(`a guest follows the wait on the turn and lookup, hint=${hint}`, async () => {
    const original = { fetch, setTimeout, random: Math.random };
    const delays: number[] = [];
    const calls: string[] = [];
    Math.random = () => 0;
    globalThis.setTimeout = ((fire: () => void, delay: number) => {
      delays.push(delay);
      queueMicrotask(fire);
    }) as typeof setTimeout;
    globalThis.fetch = async (_, options) => {
      calls.push(options!.method!);
      if (calls.length === 3) return Response.json({ status: "failed" });
      return Response.json(
        { error: { code: "service_unavailable" } },
        { status: 503, headers: { "Retry-After": hint } },
      );
    };
    try {
      const result = sendTurn(
        {
          query: "climate",
          version: 0,
          timezone: "UTC",
          top_k: 10,
          attempt: "a".repeat(32),
        },
        "session",
        () => true,
        () => {},
        0,
        undefined,
        false,
      );
      if (hint === "601") {
        await expect(result).rejects.toMatchObject({ name: "Error" });
        expect(calls).toEqual(["POST"]);
        expect(delays).toEqual([]);
        return;
      }
      await expect(result).resolves.toMatchObject({ uncommitted: "failed" });
      expect(calls).toEqual(["POST", "GET", "GET"]);
      expect(delays).toEqual([60_000, 60_000]);
    } finally {
      globalThis.fetch = original.fetch;
      globalThis.setTimeout = original.setTimeout;
      Math.random = original.random;
    }
  });
}

test("a reset during the wait prevents the next POST", async () => {
  let current = true;
  let posts = 0;
  const result = await retryWhileBusy(
    async () => {
      posts++;
      throw new ApiError(429, "busy", 1);
    },
    {
      isCurrent: () => current,
      onWait(wait) {
        if (wait) current = false;
      },
      attempts: 1,
    },
  );
  expect(result).toBeNull();
  expect(posts).toBe(1);
});

for (const stop of [true, false]) {
  test(`access and opening wait for the entry, stop=${stop}`, async ({
    page,
  }) => {
    await pauseClock(page);
    const requests = await observeRequests(page, "GET", "/api/access");
    await page.addInitScript(() => {
      Math.random = () => 0;
    });
    let checks = 0;
    let opens = 0;
    let posts = 0;
    await page.route("**/api/access", (route) =>
      ++checks === 1
        ? busy(route, "rate_limited")
        : sendAccess(route, anonymousAccess),
    );
    await page.route("**/api/session", (route) =>
      ++opens === 1
        ? busy(route, "rate_limited")
        : route.fulfill({ json: newSession }),
    );
    await page.route("**/api/turn", (route) => {
      posts++;
      return route.fulfill({ json: rejectedReply });
    });
    await page.goto("/");
    const box = page.getByRole("textbox", { name: "搜尋或追問" });
    await box.fill("河川水質");
    await box.press("Enter");
    await expect(page.locator(".access-status")).toContainText("搜尋服務忙碌");
    if (stop) {
      await page.getByRole("button", { name: "停止等待" }).click();
      await expect(
        page.getByRole("button", { name: "再試一次" }),
      ).toBeEnabled();
      await page.clock.runFor(2000);
      await requests.expectStarted(1);
      expect(checks).toBe(1);
      await page.getByRole("button", { name: "再試一次" }).click();
      await expect(box).toHaveValue("河川水質");
      await expect(
        page.getByRole("button", { name: "送出搜尋" }),
      ).toBeEnabled();
      expect(opens).toBe(0);
      expect(posts).toBe(0);
      return;
    }
    await page.clock.runFor(1000);
    await expect(page.locator(".progress-hint")).toContainText("1／3");
    expect(posts).toBe(0);
    await page.clock.runFor(1000);
    await expect(page.locator(".assistant")).toContainText("測試搜尋回覆");
    expect([checks, opens, posts]).toEqual([2, 2, 1]);
  });
}

for (const stop of [true, false]) {
  test(`a hidden tab holds a refused turn, stop=${stop}`, async ({ page }) => {
    await pauseClock(page);
    const requests = await observeRequests(page, "POST", "/api/turn");
    await page.addInitScript(() => {
      Math.random = () => 0;
      Object.defineProperty(document, "hidden", {
        configurable: true,
        value: false,
      });
    });
    const attempts: string[] = [];
    await page.route("**/api/turn", (route) => {
      attempts.push(route.request().headers()["x-search-turn"]);
      return attempts.length === 1
        ? busy(route, "rate_limited")
        : route.continue();
    });
    await page.goto("/");
    await submit(page, "河川水質");
    await expect(page.locator(".progress-hint")).toContainText("1／3");
    await page.evaluate(() => {
      Object.defineProperty(document, "hidden", { value: true });
      document.dispatchEvent(new Event("visibilitychange"));
    });
    await page.clock.runFor(2000);
    await requests.expectStarted(1);
    expect(attempts).toHaveLength(1);
    if (stop) {
      await page.getByRole("button", { name: "停止等待" }).click();
      await expect(page.locator(".search-progress")).toHaveCount(0);
    }
    await page.evaluate(() => {
      Object.defineProperty(document, "hidden", { value: false });
      document.dispatchEvent(new Event("visibilitychange"));
    });
    await page.clock.runFor(1000);
    if (stop) {
      await requests.expectStarted(1);
      expect(attempts).toHaveLength(1);
    } else {
      await expect(page.locator(".results")).toHaveCount(1);
      expect(new Set(attempts).size).toBe(2);
    }
  });
}

test("a follow-up keeps its question and version", async ({ page }) => {
  await pauseClock(page);
  await page.addInitScript(() => {
    Math.random = () => 0;
  });
  await page.goto("/");
  await ask(page, "河川水質");
  const calls: unknown[] = [];
  const attempts: string[] = [];
  await page.route("**/api/turn", (route) => {
    calls.push(route.request().postDataJSON());
    attempts.push(route.request().headers()["x-search-turn"]);
    if (calls.length === 1) return busy(route, "rate_limited");
    if (calls.length === 2) return busy(route);
    return route.continue();
  });
  await submit(page, "只要 CSV");
  for (const retry of [1, 2]) {
    await expect(page.locator(".progress-hint")).toContainText(retry + "／3");
    await expect(page.locator(".results")).toBeVisible();
    await page.clock.runFor(1000);
  }
  await expect(page.locator(".message.assistant")).toHaveCount(2);
  expect(calls).toEqual([calls[0], calls[0], calls[0]]);
  expect(new Set(attempts).size).toBe(3);
});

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
  await serveAccess(page);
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
    await serveAccess(page, access);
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
}

for (const [lang, label] of [
  ["zh-TW", "也可以下載資料集目錄，在自己的電腦上搜尋"],
  ["en", "You can also download the catalog and search it on your computer"],
  ["en", ""],
] as const) {
  test(`busy notice in ${lang} with catalog file ${Boolean(label)}`, async ({
    page,
  }) => {
    await pauseClock(page);
    await serveAccess(page, catalogAccess(Boolean(label)));
    await page.route("**/api/turn", (route) => busy(route));
    await page.goto(`/?lang=${lang}`);
    await submit(page, "氣候");
    await exhaustRetries(page);
    const alert = page.locator(".state-notice");
    await expect(alert.getByRole("alert")).toContainText(
      lang === "en" ? "Search is busy" : "搜尋服務忙碌",
    );
    const link = alert.locator('a[href="/catalog"]');
    if (!label) {
      await expect(link).toHaveCount(0);
      return;
    }
    await expect(link).toHaveText(label);
    // It must not replace a search that is open.
    await expect(link).toHaveAttribute("target", "_blank");
  });
}

for (const access of [anonymousAccess, privateAccess]) {
  test(`${access.mode}: a search that stays busy stops retrying and leaves the choice to the user`, async ({
    page,
  }) => {
    const bodies: unknown[] = [];
    await pauseClock(page);
    const requests = await observeRequests(page, "POST", "/api/turn");
    await serveAccess(page, access);
    await page.route("**/api/turn", (route) => {
      bodies.push(route.request().postDataJSON());
      return bodies.length <= 4 ? busy(route) : route.continue();
    });
    await page.goto("/");
    await submit(page, "氣候");
    await exhaustRetries(page);
    const alert = page.locator(".state-notice");
    await expect(alert).toContainText("這次的要求沒有處理", {
      timeout: 15_000,
    });
    await expect(alert).toHaveCSS(
      "border-left-color",
      await paletteColor(page, "--error-ink"),
    );
    // The first attempt plus three automatic retries, then nothing more.
    await requests.expectStarted(4);
    expect(bodies).toHaveLength(4);
    await expect(alert).not.toContainText("額度");
    await expect(alert.locator(".retry-countdown")).toBeVisible();
    await page.clock.runFor(1000);
    await expect(alert.locator(".retry-countdown")).toHaveText(
      "現在可以重試。",
    );
    await composerReady(page);
    await expect(newSearch(page)).toBeEnabled();
    await page.clock.runFor(1250);
    await requests.expectStarted(4);
    expect(bodies).toHaveLength(4);
    await alert.getByRole("button", { name: "重試這次搜尋" }).click();
    await expect(page.locator(".results")).toHaveCount(1);
    await expect(activeAlert(page)).toHaveCount(0);
    await expect(page.locator(".message.user")).toHaveCount(1);
    expect(bodies).toHaveLength(5);
    for (const body of bodies) expect(body).toEqual(bodies[0]);
  });
}

for (const [code, label] of [
  ["session_busy", "session_busy"],
  ["quota_exceeded", "quota_exceeded"],
  ["busy", "charged busy"],
  ["", "unknown refusal"],
]) {
  test(`${label} keeps the question without a download`, async ({ page }) => {
    const bodies: unknown[] = [];
    await pauseClock(page);
    const requests = await observeRequests(page, "POST", "/api/turn");
    await serveAccess(page, catalogAccess(true));
    await page.route("**/api/session", (route) =>
      route.request().method() === "GET"
        ? route.fulfill({
            status: 204,
            headers: { "X-Search-Turn-Status": "not_admitted" },
          })
        : route.continue(),
    );
    await page.route("**/api/turn", (route) => {
      bodies.push(route.request().postDataJSON());
      if (bodies.length > 1) return route.continue();
      if (code === "busy")
        return route.fulfill({
          status: 429,
          headers: { "X-Depositar-Turn-Charged": "1", "Retry-After": "1" },
          json: { error: { code } },
        });
      return busy(route, code);
    });
    await page.goto("/");
    await submit(page, "氣候");
    const alert = page.locator(".state-notice");
    const retry = alert.getByRole("button", { name: "重試這次搜尋" });
    await expect(retry).toBeVisible();
    await expect(alert.locator('a[href="/catalog"]')).toHaveCount(0);
    await page.clock.runFor(60_000);
    await requests.expectStarted(1);
    await retry.click();
    await expect(page.locator(".results")).toHaveCount(1);
    expect(bodies).toEqual([bodies[0], bodies[0]]);
  });
}

test("the entry holds manual retry without announcing each tick", async ({
  page,
}) => {
  const start = new Date("2026-11-12T12:00:00Z");
  await pauseClock(page, start);
  await page.addInitScript(() => {
    Math.random = () => 0;
  });
  await serveAccess(page, catalogAccess(true));
  const bodies: unknown[] = [];
  await page.route("**/api/turn", (route) => {
    bodies.push(route.request().postDataJSON());
    return bodies.length <= 4
      ? busy(route, "rate_limited", 5)
      : route.continue();
  });
  await page.goto("/");
  const region = page.getByRole("alert");
  await expect(region).toBeEmpty();
  const original = await region.elementHandle();
  await submit(page, "氣候");
  for (let i = 1; i <= 3; i++) {
    await expect(page.locator(".progress-hint")).toContainText(i + "／3");
    await page.clock.runFor(5_000);
  }
  const alert = page.locator(".state-notice");
  const button = alert.getByRole("button", { name: "重試這次搜尋" });
  await expect(button).toBeDisabled();
  await expect(alert.locator('a[href="/catalog"]')).toHaveCount(0);
  const countdown = alert.locator(".retry-countdown");
  const live = alert.locator('[aria-live="polite"]');
  await expect(button).toHaveAccessibleDescription("5 秒後可以重試。");
  await expect(live).toBeEmpty();
  await expect(countdown).toHaveAttribute("aria-hidden", "true");
  await expect(region).not.toBeEmpty();
  await expect(region.getByRole("button")).toHaveCount(0);
  await expect(region.locator(".retry-countdown")).toHaveCount(0);
  // The wait is on the screen once. A screen reader hears it once.
  await expect(alert.getByText("5 秒後可以重試。")).toHaveCount(2);
  const spoken = region.getByText("5 秒後可以重試。");
  await expect(spoken).toHaveClass("sr-only");
  expect(await region.evaluate((node, old) => node === old, original)).toBe(
    true,
  );
  await page.clock.runFor(4_500);
  await expect(countdown).toHaveText("1 秒後可以重試。");
  await expect(spoken).toHaveCount(1);
  await expect(live).toBeEmpty();
  await expect(button).toBeDisabled();
  expect(bodies).toHaveLength(4);
  await page.clock.runFor(500);
  await expect(live).toHaveText("現在可以重試。");
  await expect(spoken).toHaveCount(0);
  await expect(region).not.toContainText("秒後");
  await expect(button).toBeEnabled();
  await expect(button).toHaveAccessibleDescription("");
  await button.press("Enter");
  await expect(page.locator(".results")).toHaveCount(1);
  expect(bodies).toHaveLength(5);
  for (const body of bodies) expect(body).toEqual(bodies[0]);
});

test("jitter preserves a busy retry that fits the remaining budget", async ({
  page,
}) => {
  await page.clock.install({ time: new Date("2026-11-12T12:00:00Z") });
  await page.clock.pauseAt(new Date("2026-11-12T12:00:01Z"));
  await page.addInitScript(() => {
    Math.random = () => 0.8;
  });
  await serveAccess(page);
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

    test("the countdown ends when the button works again", async ({ page }) => {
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
      const countdown = alert.locator(".retry-countdown");
      await expect(button).toBeDisabled();
      const counting = await countdown.innerText();
      expect(counting).toMatch(/\d/);
      await page.clock.runFor(5000);
      await expect(button).toBeEnabled();
      await expect(countdown).not.toHaveText(/\d/, { timeout: 10_000 });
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

test("a busy summary explains the wait before a manual retry", async () => {
  const original = globalThis.fetch;
  const finished = Promise.withResolvers<string>();
  let calls = 0;
  globalThis.fetch = async () => {
    calls++;
    return Response.json(
      { error: { code: "busy" } },
      { status: 429, headers: { "Retry-After": "60" } },
    );
  };
  try {
    function Summary() {
      const overviews = useOverviews(
        () => true,
        (_, view) => {
          if (view?.state === "failed")
            finished.resolve(localize(view.message));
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
          },
          version: 1,
          cited: 2,
        },
        false,
      );
      return null;
    }
    renderToStaticMarkup(createElement(Summary));
    expect(await finished.promise).toContain(getMessages().retryHint(60));
    expect(calls).toBe(1);
  } finally {
    globalThis.fetch = original;
  }
});

test("a stopped summary can be generated and stopped again", async () => {
  const original = globalThis.fetch;
  const calls: unknown[] = [];
  globalThis.fetch = async (_, init) => {
    calls.push(JSON.parse(String(init?.body)));
    return Response.json(
      { error: { code: "rate_limited" } },
      { status: 429, headers: { "Retry-After": "10" } },
    );
  };
  try {
    const generate = Promise.withResolvers<() => void>();
    let offered = Promise.withResolvers<void>();
    let stop: (() => void) | undefined;
    let waiting = Promise.withResolvers<void>();
    function Summary() {
      const overviews = useOverviews(
        () => true,
        (_, view) => {
          if (view?.state === "loading" && view.stop) {
            stop = view.stop;
            waiting.resolve();
          }
          if (view?.state === "offered") offered.resolve();
        },
      );
      generate.resolve(() => overviews.retry("reply"));
      overviews.request(
        "reply",
        {
          session: {
            token: "session",
            version: 1,
            expires_in: 1800,
            max_turns: 20,
          },
          version: 1,
          cited: 2,
        },
        false,
      );
      return null;
    }
    renderToStaticMarkup(createElement(Summary));
    await waiting.promise;
    stop!();
    await offered.promise;
    offered = Promise.withResolvers<void>();
    waiting = Promise.withResolvers<void>();
    const retry = await generate.promise;
    retry();
    await waiting.promise;
    // A second click from the previous render must not start a third request.
    retry();
    stop!();
    await offered.promise;
    expect(calls).toHaveLength(2);
    expect(calls[1]).toMatchObject({ manual: true });
  } finally {
    globalThis.fetch = original;
  }
});

for (const [name, end] of Object.entries({
  "until the visitor stops it": "stop",
  "until it arrives": "arrive",
  "until it fails": "fail",
  "while the visitor types": "type",
})) {
  test(`a rate-limited summary waits beside the cards ${name}`, async ({
    page,
  }) => {
    await pauseClock(page);
    await page.addInitScript(() => {
      Math.random = () => 0;
    });
    let calls = 0;
    await page.route("**/api/overview", (route) => {
      if (++calls === 1)
        return route.fulfill({
          status: 429,
          headers: { "Retry-After": "1" },
          json: { error: { code: "rate_limited" } },
        });
      return end === "fail"
        ? route.fulfill({ status: 500, json: { error: { code: "internal" } } })
        : route.fulfill({ json: summaryReply });
    });
    await page.goto("/");
    await ask(page, "颱風路徑");
    const panel = page.getByRole("region", { name: "AI 摘要" });
    await expect(panel).toContainText("服務忙碌，等待中。");
    await expect(page.locator(".result-card").first()).toBeVisible();
    const button = panel.getByRole("button", { name: "停止等待" });
    const box = page.getByRole("search").getByRole("textbox");
    if (end === "type") await box.pressSequentially("河川");
    else await button.focus();
    if (end === "stop") await page.keyboard.press("Enter");
    await page.clock.runFor(1000);
    await expect(button).toHaveCount(0);
    // The button goes before the request arrives here.
    await expect.poll(() => calls).toBe(end === "stop" ? 1 : 2);
    if (end === "type") {
      await box.pressSequentially("水");
      await expect(box).toHaveValue("河川水");
      await expect(box).toBeFocused();
      return;
    }
    if (end === "arrive") {
      await expect(panel.locator(".overview-cite")).toHaveCount(1);
      await expect(panel.getByRole("heading")).toBeFocused();
      return;
    }
    // One line takes the place of the summary, and has no visible heading.
    await expect(panel).toHaveClass("overview-line");
    await expect(page.locator(".result-total")).toBeFocused();
    if (end === "fail") return;
    await panel.getByRole("button", { name: "產生 AI 摘要" }).click();
    await expect(panel.locator(".overview-cite")).toHaveCount(1);
    expect(calls).toBe(2);
  });
}
