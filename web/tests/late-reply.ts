import type { Page, Route } from "@playwright/test";
import { expect } from "@playwright/test";

import { status } from "./trace-fixture";

/** The site has no answer to this lookup any more, and no saved search. */
export function sendLostAnswer(route: Route, version: number) {
  const isLookup = !!route.request().headers()["x-search-turn"];
  return route.fulfill({
    json: isLookup ? { status: "committed", version } : { trace: status() },
  });
}

/** Count sends in the page, before Playwright sees the request. */
export async function observeRequests(
  page: Page,
  verb: string,
  endpoint: string,
) {
  await page.addInitScript(
    ({ method, path }) => {
      const original = window.fetch;
      let started = 0;
      let finished = 0;
      // A task after the body settles lets the page schedule its next
      // timer in a microtask, even when the test has paused the clock.
      const tasks = new MessageChannel();
      tasks.port1.onmessage = () => {
        document.documentElement.dataset.finished = String(++finished);
      };
      const done = () => {
        tasks.port2.postMessage(null);
      };
      window.fetch = async (input, init) => {
        if (input !== path || init?.method !== method)
          return original(input, init);
        document.documentElement.dataset.started = String(++started);
        try {
          const response = await original(input, init);
          const read = response.json.bind(response);
          response.json = () => read().finally(done);
          return response;
        } catch (error) {
          done();
          throw error;
        }
      };
    },
    { method: verb, path: endpoint },
  );
  const root = page.locator("html");
  const finished = (count: number) =>
    expect(root).toHaveAttribute("data-finished", String(count));
  return {
    finished,
    async advance(delays: number[]) {
      for (const [index, delay] of delays.entries()) {
        await finished(index + 1);
        await page.clock.runFor(delay);
      }
    },
    async expectStarted(count: number) {
      expect(await root.getAttribute("data-started")).toBe(String(count));
    },
  };
}

/** Wait for the reconnect timer to be scheduled before advancing the page. */
export async function reconnect(
  page: Page,
  delay: number,
  said = "正在重新連線",
) {
  await expect(page.locator(".turn-announcement")).toContainText(said);
  await page.clock.runFor(delay);
}

/** Let the first matching response reach the page even after cancellation. */
export async function observeLateReply(
  page: Page,
  verb: string,
  endpoint: string,
) {
  await page.addInitScript(
    ({ method, path }) => {
      const original = window.fetch;
      let first = true;
      window.fetch = async (input, init) => {
        if (!first || input !== path || init?.method !== method)
          return original(input, init);
        first = false;
        const response = await original(input, { ...init, signal: undefined });
        const read = response.json.bind(response);
        response.json = async () => {
          const body: unknown = await read();
          // Let the continuations of the request run before the assertions.
          requestAnimationFrame(() => {
            document.documentElement.dataset.lateReply = "read";
          });
          return body;
        };
        return response;
      };
    },
    { method: verb, path: endpoint },
  );
  return async () => {
    await expect(page.locator("html")).toHaveAttribute(
      "data-late-reply",
      "read",
    );
  };
}
