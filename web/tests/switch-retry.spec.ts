import { expect, test } from "@playwright/test";
import type { Page, Request } from "@playwright/test";
import { anonymousAccess } from "./access-fixture";

const input = (page: Page) => page.getByRole("textbox", { name: "搜尋或追問" });

async function submit(page: Page) {
  await page.goto("/");
  await input(page).fill("氣候資料");
  await page.getByRole("button", { name: "送出搜尋" }).click();
}

function identity(request: Request) {
  return {
    token: request.headers().authorization,
    attempt: request.headers()["x-search-turn"]?.replace(/^v2:/, ""),
  };
}

for (const outage of [
  "repeated 502s",
  "network reset",
  "lost reply",
] as const) {
  test(`recovers a turn through the real BFF after ${outage}`, async ({
    page,
  }) => {
    const exchanges: string[] = [];
    const lookups: ReturnType<typeof identity>[] = [];
    const posts: {
      identity: ReturnType<typeof identity>;
      body: string | null;
    }[] = [];
    const committed: number[] = [];
    await page.route("**/api/session", async (route) => {
      if (route.request().method() !== "GET") return route.continue();
      lookups.push(identity(route.request()));
      if (outage !== "network reset" && lookups.length === 1) {
        exchanges.push("GET 502");
        return route.fulfill({ status: 502, body: "Bad Gateway" });
      }
      const response = await route.fetch();
      exchanges.push(`GET ${response.status()}`);
      await route.fulfill({ response });
    });
    await page.route("**/api/turn", async (route) => {
      expect(route.request().headers()["x-search-turn"]).toMatch(/^v2:/);
      posts.push({
        identity: identity(route.request()),
        body: route.request().postData(),
      });
      if (outage === "repeated 502s" && posts.length <= 3) {
        exchanges.push("POST 502");
        return route.fulfill({ status: 502, body: "Bad Gateway" });
      }
      if (outage === "network reset" && posts.length === 1) {
        exchanges.push("POST reset");
        return route.abort("connectionreset");
      }
      const response = await route.fetch();
      expect(response.status()).toBe(200);
      committed.push((await response.json()).version);
      if (outage === "lost reply") {
        exchanges.push("POST reply lost");
        return route.abort("connectionreset");
      }
      exchanges.push("POST 200");
      await route.fulfill({ response });
    });

    await submit(page);
    await expect(page.locator(".results")).toHaveCount(1, { timeout: 12_000 });
    await expect(input(page)).toBeEnabled();
    await expect(page.getByRole("alert")).toHaveCount(0);
    await expect(page.locator(".message.user")).toHaveCount(1);
    expect(posts[0].identity.attempt).toMatch(/^0:[a-f0-9]{32}$/);
    for (const post of posts) expect(post).toEqual(posts[0]);
    for (const lookup of lookups) expect(lookup).toEqual(posts[0].identity);
    expect(committed).toEqual([1]);
    expect(exchanges).toEqual(
      {
        "repeated 502s": [
          "POST 502",
          "GET 502",
          "GET 204",
          "POST 502",
          "GET 204",
          "POST 502",
          "GET 204",
          "POST 200",
        ],
        "network reset": ["POST reset", "GET 204", "POST 200"],
        "lost reply": ["POST reply lost", "GET 502", "GET 200"],
      }[outage],
    );
  });
}

test("repeated gateway failures back off with jitter and stop within the recovery budget", async ({
  page,
}) => {
  await page.addInitScript(() => {
    Math.random = () => 0.8;
  });
  const sent: number[] = [];
  const scheduled: number[] = [];
  const attempts: ReturnType<typeof identity>[] = [];
  let recovered = false;
  await page.route("**/api/turn", (route) => {
    sent.push(performance.now());
    attempts.push(identity(route.request()));
    return recovered ? route.continue() : route.fulfill({ status: 502 });
  });
  await page.goto("/");
  await page.exposeFunction("recordScheduledWait", (delay: number) => {
    scheduled.push(delay);
  });
  await page.evaluate(() => {
    const original = window.setTimeout;
    window.setTimeout = (callback, delay, ...args) => {
      if (delay && delay >= 500 && delay < 3_000)
        void (
          window as typeof window & {
            recordScheduledWait: (delay: number) => Promise<void>;
          }
        ).recordScheduledWait(delay);
      return original(callback, delay, ...args);
    };
  });
  await input(page).fill("氣候資料");
  await page.getByRole("button", { name: "送出搜尋" }).click();
  await expect(page.getByRole("status")).toContainText("正在重新連線");
  await expect(page.getByRole("alert")).toHaveCount(0);
  await expect(page.getByRole("alert")).toContainText("本輪未提交", {
    timeout: 12_000,
  });

  const elapsed = performance.now() - sent[0];
  expect(elapsed).toBeGreaterThanOrEqual(9_300);
  expect(elapsed).toBeLessThan(11_500);
  expect(sent.length).toBeGreaterThanOrEqual(5);
  expect(sent.length).toBeLessThanOrEqual(6);
  const delays = [600, 1_200, 2_400, 2_400, 2_400].slice(0, sent.length - 1);
  expect(scheduled.slice(0, delays.length)).toEqual(delays);
  for (const [index, delay] of delays.entries()) {
    const interval = sent[index + 1] - sent[index];
    expect(interval).toBeGreaterThanOrEqual(delay - 50);
    expect(interval).toBeLessThan(delay + 800);
  }

  recovered = true;
  await page.getByRole("button", { name: "重試這次搜尋" }).click();
  await expect(page.locator(".results")).toHaveCount(1);
  expect(attempts[0].attempt).toMatch(/^0:[a-f0-9]{32}$/);
  for (const attempt of attempts.slice(0, -1))
    expect(attempt).toEqual(attempts[0]);
  expect(attempts.at(-1)?.token).toBe(attempts[0].token);
  expect(attempts.at(-1)?.attempt).not.toBe(attempts[0].attempt);
});

for (const reply of ["delivered", "lost again"] as const) {
  test(`a slow replay uses the normal search timeout with the reply ${reply}`, async ({
    page,
  }) => {
    const posts: ReturnType<typeof identity>[] = [];
    const lookups: ReturnType<typeof identity>[] = [];
    let release = () => {};
    const hold = new Promise<void>((resolve) => {
      release = resolve;
    });
    await page.route("**/api/session", (route) => {
      if (route.request().method() === "GET")
        lookups.push(identity(route.request()));
      return route.continue();
    });
    await page.route("**/api/turn", async (route) => {
      posts.push(identity(route.request()));
      if (posts.length === 1) return route.abort("connectionreset");
      await hold;
      const response = await route.fetch();
      expect(response.status()).toBe(200);
      if (reply === "lost again") return route.abort("connectionreset");
      await route.fulfill({ response });
    });

    await submit(page);
    try {
      await expect.poll(() => posts.length).toBe(2);
      await expect(page.getByRole("status")).toContainText("正在處理你的搜尋");
      await new Promise((resolve) => setTimeout(resolve, 10_200));
      await expect(page.getByRole("alert")).toHaveCount(0);
      expect(lookups).toEqual([posts[0]]);
    } finally {
      release();
    }
    await expect(page.locator(".results")).toHaveCount(1);
    expect(posts).toEqual([posts[0], posts[0]]);
    expect(lookups).toEqual(
      reply === "lost again" ? [posts[0], posts[0]] : [posts[0]],
    );
  });
}

test("a lost replay keeps checking the running attempt after the resend window", async ({
  page,
}) => {
  const posts: ReturnType<typeof identity>[] = [];
  const lookups: ReturnType<typeof identity>[] = [];
  let lostAt: number | null = null;
  await page.route("**/api/session", (route) => {
    if (route.request().method() !== "GET") return route.continue();
    lookups.push(identity(route.request()));
    if (lostAt !== null && performance.now() - lostAt < 11_000)
      return route.fulfill({
        status: 429,
        headers: { "Retry-After": "1" },
        json: { error: { code: "busy" } },
      });
    return route.continue();
  });
  await page.route("**/api/turn", async (route) => {
    posts.push(identity(route.request()));
    if (posts.length === 2) {
      expect((await route.fetch()).status()).toBe(200);
      lostAt = performance.now();
    }
    await route.abort("connectionreset");
  });
  await submit(page);
  await expect(page.locator(".results")).toHaveCount(1, { timeout: 17_000 });
  expect(posts).toEqual([posts[0], posts[0]]);
  expect(lookups.length).toBeGreaterThan(2);
  for (const checked of lookups) expect(checked).toEqual(posts[0]);
});

test("a slow lookup after busy recovers the turn beyond the resend window", async ({
  page,
}) => {
  const posts: ReturnType<typeof identity>[] = [];
  const lookups: ReturnType<typeof identity>[] = [];
  let lostAt = 0;
  let release = () => {};
  const hold = new Promise<void>((resolve) => {
    release = resolve;
  });
  await page.route("**/api/turn", async (route) => {
    posts.push(identity(route.request()));
    expect((await route.fetch()).status()).toBe(200);
    lostAt = performance.now();
    await route.abort("connectionreset");
  });
  await page.route("**/api/session", async (route) => {
    if (route.request().method() !== "GET") return route.continue();
    lookups.push(identity(route.request()));
    if (lookups.length === 1) {
      await new Promise((resolve) => setTimeout(resolve, 6_500));
      return route.fulfill({
        status: 429,
        headers: { "Retry-After": "1" },
        json: { error: { code: "busy" } },
      });
    }
    await new Promise((resolve) => setTimeout(resolve, 3_500));
    await hold;
    await route.continue();
  });

  await submit(page);
  try {
    await expect.poll(() => lookups.length, { timeout: 10_000 }).toBe(2);
    await new Promise((resolve) =>
      setTimeout(resolve, Math.max(0, 10_400 - (performance.now() - lostAt))),
    );
    await expect(input(page)).toBeDisabled({ timeout: 1_000 });
    await expect(page.getByRole("alert")).toHaveCount(0);
  } finally {
    release();
  }
  await expect(page.locator(".results")).toHaveCount(1, { timeout: 7_000 });
  await expect(input(page)).toBeEnabled();
  expect(posts).toHaveLength(1);
  expect(lookups).toEqual([posts[0], posts[0]]);
});

test("an older BFF can serve a manual retry and its 204 never authorizes a replay", async ({
  page,
}) => {
  const wireAttempts: string[] = [];
  let lookups = 0;
  await page.route("**/api/session", (route) => {
    if (route.request().method() !== "GET") return route.continue();
    lookups++;
    return route.fulfill({ status: 204 });
  });
  await page.route("**/api/turn", (route) => {
    const attempt = route.request().headers()["x-search-turn"];
    wireAttempts.push(attempt);
    if (attempt.startsWith("v2:"))
      return route.fulfill({
        status: 422,
        json: { error: { code: "invalid_request" } },
      });
    if (wireAttempts.length === 2) return route.fulfill({ status: 502 });
    return route.continue();
  });
  await submit(page);
  await expect(page.getByRole("alert")).toContainText("本輪未提交");
  expect(lookups).toBe(1);
  expect(wireAttempts).toEqual([`v2:${wireAttempts[1]}`, wireAttempts[1]]);
  await page.getByRole("button", { name: "重試這次搜尋" }).click();
  await expect(page.locator(".results")).toHaveCount(1);
  expect(wireAttempts.slice(2)).toEqual([
    `v2:${wireAttempts[3]}`,
    wireAttempts[3],
  ]);
  expect(wireAttempts[3]).not.toBe(wireAttempts[1]);
});

test("a lookup on an older BFF cannot authorize resending a v2 attempt", async ({
  page,
}) => {
  let posts = 0;
  await page.route("**/api/session", (route) => {
    if (route.request().method() !== "GET") return route.continue();
    return route.fulfill({ status: 204 });
  });
  await page.route("**/api/turn", (route) => {
    posts++;
    expect(route.request().headers()["x-search-turn"]).toMatch(/^v2:/);
    return route.abort("connectionreset");
  });
  await submit(page);
  await expect(
    page.getByRole("button", { name: "重試這次搜尋" }),
  ).toBeVisible();
  expect(posts).toBe(1);
});

for (const [lookup, interruptedPosts] of [
  ["legacy 204", 1],
  ["tagged 204", 1],
  ["two tagged 204s", 2],
] as const) {
  test(`manual retry recovers a late legacy commit after ${lookup}`, async ({
    page,
  }) => {
    const lookups: ReturnType<typeof identity>[] = [];
    const posts: Request[] = [];
    await page.route("**/api/session", async (route) => {
      if (route.request().method() !== "GET") return route.continue();
      lookups.push(identity(route.request()));
      if (lookups.length > interruptedPosts) return route.continue();
      if (lookup === "legacy 204") return route.fulfill({ status: 204 });
      const response = await route.fetch();
      expect(response.status()).toBe(204);
      expect(response.headers()["x-search-turn-status"]).toBe("not_admitted");
      await route.fulfill({ response });
    });
    await page.route("**/api/turn", async (route) => {
      const request = route.request();
      if (
        request.headers()["x-search-turn"].startsWith("v2:") &&
        (posts.length < interruptedPosts || lookup === "legacy 204")
      )
        return route.fulfill({
          status: 422,
          json: { error: { code: "invalid_request" } },
        });
      posts.push(request);
      if (posts.length <= interruptedPosts)
        return route.abort("connectionreset");
      const response = await route.fetch();
      expect(response.status()).toBe(409);
      await route.fulfill({ response });
    });

    await submit(page);
    const retry = page.getByRole("button", { name: "重試這次搜尋" });
    await expect(retry).toBeVisible();
    if (interruptedPosts === 2) {
      await retry.click();
      await expect.poll(() => lookups.length).toBe(2);
      await expect(retry).toBeVisible();
    }
    const [original] = posts;
    const completed = await page.request.post(original.url(), {
      headers: {
        ...original.headers(),
        origin: new URL(original.url()).origin,
      },
      data: original.postDataJSON(),
    });
    expect(completed.status()).toBe(200);

    await retry.click();
    await expect(page.locator(".results")).toHaveCount(1);
    await expect(input(page)).toBeEnabled();
    await expect(page.locator(".message.user")).toHaveCount(1);
    expect(posts).toHaveLength(interruptedPosts + 1);
    const interrupted = posts.slice(0, interruptedPosts).map(identity);
    expect(lookups).toEqual([
      interrupted[0],
      ...(interruptedPosts === 2
        ? [
            {
              token: identity(original).token,
              attempt: [interrupted[1].attempt, interrupted[0].attempt].join(
                ",",
              ),
            },
          ]
        : []),
      {
        token: identity(original).token,
        attempt: posts.map((post) => identity(post).attempt).join(","),
      },
    ]);
  });
}

for (const oldLookup of [false, true]) {
  test(`recovers the second interrupted attempt with ${oldLookup ? "legacy sequential lookup" : "one slow lookup"}`, async ({
    page,
  }) => {
    const posts: Request[] = [];
    const recoveryLookups: string[] = [];
    let committed = false;
    await page.route("**/api/session", async (route) => {
      if (route.request().method() !== "GET") return route.continue();
      if (!committed) return route.continue();
      const key = identity(route.request()).attempt!;
      recoveryLookups.push(key);
      if (oldLookup && key.includes(","))
        return route.fulfill({
          status: 422,
          json: { error: { code: "invalid_request" } },
        });
      const response = await route.fetch();
      if (!oldLookup)
        await new Promise((resolve) => setTimeout(resolve, 6_000));
      await route.fulfill({ response });
    });
    await page.route("**/api/turn", async (route) => {
      const request = route.request();
      if (!committed && request.headers()["x-search-turn"].startsWith("v2:"))
        return route.fulfill({
          status: 422,
          json: { error: { code: "invalid_request" } },
        });
      posts.push(request);
      if (!committed) return route.abort("connectionreset");
      const response = await route.fetch();
      expect(response.status()).toBe(409);
      await route.fulfill({ response });
    });

    await submit(page);
    const retry = page.getByRole("button", { name: "重試這次搜尋" });
    await expect(retry).toBeVisible();
    await retry.click();
    await expect.poll(() => posts.length).toBe(2);
    await expect(retry).toBeVisible();

    const second = posts[1];
    const response = await page.request.post(second.url(), {
      headers: { ...second.headers(), origin: new URL(second.url()).origin },
      data: second.postDataJSON(),
    });
    expect(response.status()).toBe(200);
    committed = true;
    await retry.click();
    await expect(page.locator(".results")).toHaveCount(1, { timeout: 12_000 });
    await expect(page.locator(".message.user")).toHaveCount(1);
    expect(posts).toHaveLength(3);
    const [firstId, secondId, thirdId] = posts.map(
      (post) => identity(post).attempt,
    );
    if (oldLookup) {
      expect(recoveryLookups).toEqual([
        [firstId, secondId, thirdId].join(","),
        firstId,
        secondId,
      ]);
    } else {
      expect(recoveryLookups).toHaveLength(1);
    }
  });
}

test("attempt capacity allows one manual submission at a time", async ({
  page,
}) => {
  const protectedPosts: string[] = [];
  const singlePosts: string[] = [];
  await page.route("**/api/turn", (route) => {
    const key = route.request().headers()["x-search-turn"];
    if (key.startsWith("v2:")) {
      protectedPosts.push(key.slice(3));
      return route.fulfill({
        status: 409,
        json: { error: { code: "attempt_capacity" } },
      });
    }
    singlePosts.push(key);
    return singlePosts.length === 1
      ? route.fulfill({
          status: 429,
          headers: { "Retry-After": "1" },
          json: { error: { code: "busy" } },
        })
      : route.continue();
  });
  await submit(page);
  const retry = page.getByRole("button", { name: "重試這次搜尋" });
  await expect(retry).toBeEnabled();
  expect(singlePosts).toHaveLength(1);
  await retry.click();
  await expect(page.locator(".results")).toHaveCount(1);
  expect(singlePosts).toHaveLength(2);
  expect(singlePosts).toEqual(protectedPosts);
  expect(singlePosts[1]).not.toBe(singlePosts[0]);
});

test("a confirmed upstream failure preserves the current search and manual retry", async ({
  page,
}) => {
  await submit(page);
  await expect(page.locator(".results")).toHaveCount(1);

  const attempts: { token?: string; body: unknown }[] = [];
  let lookups = 0;
  await page.route("**/api/session", (route) => {
    if (route.request().method() !== "GET") return route.continue();
    lookups++;
    return route.fulfill({ status: 502 });
  });
  await page.route("**/api/turn", (route) => {
    const request = route.request();
    attempts.push({
      token: identity(request).token,
      body: request.postDataJSON(),
    });
    return attempts.length === 1
      ? route.fulfill({
          status: 503,
          json: { error: { code: "upstream_unavailable" } },
        })
      : route.continue();
  });

  await input(page).fill("只要 CSV");
  await page.getByRole("button", { name: "送出搜尋" }).click();
  const retry = page.getByRole("button", { name: "重試這次搜尋" });
  await expect(page.getByRole("alert")).toContainText("條件未修改", {
    timeout: 12_000,
  });
  await expect(retry).toBeVisible();
  await expect(input(page)).toBeEnabled();
  await expect(page.locator(".results")).toHaveCount(1);

  const reply = page.waitForResponse("**/api/turn");
  await retry.click();
  const committed = await (await reply).json();
  expect(committed.version).toBe(2);
  expect(committed.result.state.formats.include).toEqual(["CSV"]);
  expect(attempts).toEqual([attempts[0], attempts[0]]);
  expect(lookups).toBe(0);
});

test("tabs spread their first reconnect lookup with jitter", async ({
  page,
}) => {
  const other = await page.context().newPage();
  const waits: number[][] = [[], []];
  await Promise.all(
    [page, other].map(async (tab, index) => {
      await tab.exposeFunction("recordReconnectWait", (delay: number) => {
        waits[index].push(delay);
      });
      await tab.addInitScript((random) => {
        Math.random = () => random;
        const original = window.setTimeout;
        window.setTimeout = (callback, delay, ...args) => {
          if (delay && delay >= 500 && delay <= 625)
            void (
              window as typeof window & {
                recordReconnectWait: (ms: number) => Promise<void>;
              }
            ).recordReconnectWait(delay);
          return original(callback, delay, ...args);
        };
      }, index * 0.8);
      let posts = 0;
      await tab.route("**/api/turn", (route) =>
        ++posts === 1 ? route.abort("connectionreset") : route.continue(),
      );
      await tab.route("**/api/session", async (route) => {
        if (route.request().method() === "GET")
          expect(waits[index]).toEqual([index === 0 ? 500 : 600]);
        await route.continue();
      });
      await submit(tab);
      await expect(tab.locator(".results")).toHaveCount(1);
      expect(posts).toBe(2);
    }),
  );
});

test("a stalled first lookup times out without authorizing another POST", async ({
  page,
}) => {
  let started = 0;
  let lookups = 0;
  let posts = 0;
  let resume = () => {};
  const hold = new Promise<void>((resolve) => {
    resume = resolve;
  });
  await page.route("**/api/session", async (route) => {
    if (route.request().method() !== "GET") return route.continue();
    lookups++;
    started = performance.now();
    await hold;
    await route.abort().catch(() => {});
  });
  await page.route("**/api/turn", (route) => {
    posts++;
    return route.fulfill({ status: 503 });
  });
  await submit(page);
  try {
    await expect(page.getByRole("status")).toContainText("正在重新連線");
    await expect(page.getByRole("alert")).toContainText("無法確認本輪狀態", {
      timeout: 12_000,
    });
  } finally {
    resume();
  }
  expect(performance.now() - started).toBeGreaterThanOrEqual(9_800);
  expect(performance.now() - started).toBeLessThan(11_500);
  expect(lookups).toBe(1);
  expect(posts).toBe(1);
  await expect(input(page)).toBeDisabled();
});

for (const code of [
  "public_entry_maintenance",
  "quota_exceeded",
  "rate_limited",
  "anonymous",
]) {
  test(`does not replay a turn after 503 for ${code}`, async ({ page }) => {
    const exchanges: string[] = [];
    if (code === "anonymous")
      await page.route("**/api/access", (route) =>
        route.fulfill({ json: anonymousAccess }),
      );
    await page.route("**/api/session", (route) => {
      if (route.request().method() !== "GET") return route.continue();
      exchanges.push("GET");
      return route.fulfill({ status: 204 });
    });
    await page.route("**/api/turn", (route) => {
      exchanges.push("POST");
      if (code === "anonymous")
        expect(identity(route.request()).attempt).toBeUndefined();
      return route.fulfill({
        status: 503,
        json: { error: { code: code === "anonymous" ? "unavailable" : code } },
      });
    });
    await submit(page);
    await expect(page.getByRole("alert")).toBeVisible();
    await expect(page.getByRole("status")).toHaveCount(0);
    expect(exchanges).toEqual(["POST"]);
  });
}
