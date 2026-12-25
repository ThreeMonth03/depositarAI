import type { Page } from "@playwright/test";
import { expect } from "@playwright/test";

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
