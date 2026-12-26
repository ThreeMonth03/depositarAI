import { readFile } from "node:fs/promises";

import { expect, test } from "@playwright/test";

import { pauseClock } from "./access-fixture";

test("a diagram gives up on a file that never arrives", async ({ page }) => {
  const script = await readFile("../docs/theme/diagram.js", "utf8");
  await pauseClock(page);
  const silent = "data:text/javascript,await new Promise(() => {})";
  await page.setContent(`
    <script type="importmap">
      {"imports":{"layout-elk":"${silent}","panzoom":"${silent}"}}
    </script>
    <script type="application/json" id="diagram-words">
      {"help":"Move","touch":"Move","failed":"Unavailable"}
    </script>
    <pre class="diagram">A --> B</pre>
    <script>window.mermaid = {}</script>
    <script type="module">${script}</script>
  `);
  await expect(page.locator("figcaption")).toHaveText("Move");
  await page.clock.runFor(15_000);
  await expect(page.locator("figcaption")).toHaveText("Unavailable");
  await expect(page.getByText("A --> B")).toHaveCount(0);
});
