import { mkdir, writeFile } from "node:fs/promises";
import { join } from "node:path";
import { argv } from "node:process";

import { chromium, expect } from "@playwright/test";

const labels = {
  "zh-TW": { composer: "搜尋或追問", submit: "送出搜尋", overview: "AI 摘要" },
  en: {
    composer: "Search or ask a follow-up",
    submit: "Search",
    overview: "AI summary",
  },
};
const [baseUrl, outputDir, query, lang = "zh-TW", ...extra] = argv.slice(2);
if (!baseUrl || !outputDir || !query?.trim() || !labels[lang] || extra.length) {
  throw new Error(
    'Usage: node web/acceptance/readme-screenshots.mjs BASE_URL OUTPUT_DIR "DEMO QUERY" [zh-TW|en]',
  );
}
const text = labels[lang];

const url = new URL(baseUrl);
url.searchParams.set("lang", lang);

const viewport = { width: 1280, height: 800 };
const maxBytes = 300_000;
const resultTimeout = 180_000;
const shot = { type: "png", animations: "disabled", scale: "css" };

const browser = await chromium.launch();
try {
  const page = await browser.newPage({
    viewport,
    colorScheme: "light",
    locale: lang,
    reducedMotion: "reduce",
  });

  await page.goto(url.href);
  const language = page.locator("html");
  const composer = page.getByRole("textbox", {
    name: text.composer,
  });
  await expect(language).toHaveAttribute("lang", lang);
  await expect(composer).toBeEditable({ timeout: 30_000 });
  const home = await page.screenshot(shot);

  await composer.fill(query.trim());
  await page.getByRole("button", { name: text.submit, exact: true }).click();
  const results = page.locator(".results").last();
  await expect(results.locator(".result-card:visible").first()).toBeVisible({
    timeout: resultTimeout,
  });
  // Citations appear only after the overview has been checked and rendered.
  const summary = results.getByRole("region", { name: text.overview });
  await expect(summary.locator(".overview-cite").first()).toBeVisible({
    timeout: resultTimeout,
  });
  await expect(language).toHaveAttribute("lang", lang);
  const result = await page.screenshot(shot);

  const screenshots = [
    ["home.png", home],
    ["results.png", result],
  ];
  await mkdir(outputDir, { recursive: true });
  for (const [name, png] of screenshots) {
    await writeFile(join(outputDir, name), png);
    console.log(`${name} (${png.length} bytes)`);
  }
  if (screenshots.some(([, png]) => png.length >= maxBytes)) {
    throw new Error("Each PNG must be under 300 KB.");
  }
} finally {
  await browser.close();
}
