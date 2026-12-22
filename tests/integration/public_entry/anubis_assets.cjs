const assert = require("node:assert/strict");
const { chromium } = require("playwright");

// The page evaluates one callback, which reads its fonts.
/* global CSSFontFaceRule, document */
const pathname = (url) => new URL(url).pathname;

async function challengeAssets() {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage({
      ignoreHTTPSErrors: true,
      locale: "zh-TW",
    });
    const observed = new Map();
    page.on("response", (response) => {
      observed.set(pathname(response.url()), response.status());
    });
    const isProof = (url) => pathname(url).endsWith("/api/pass-challenge");
    await page.route(isProof, (route) => route.abort());
    const assets = [
      /\/static\/js\/worker\/sha256\.mjs$/,
      /\/static\/locales\/[\w-]+\.json$/,
      /\/xess\/xess\.min\.css$/,
    ].map((pattern) =>
      page.waitForResponse(
        (response) => pattern.test(pathname(response.url())),
        { timeout: 20_000 },
      ),
    );
    const proofRequest = page.waitForRequest((request) =>
      isProof(request.url()),
    );
    const challenge = page
      .goto("https://public.test:9443/verify")
      .then(async (response) => {
        assert.equal(response.status(), 403);
        const faces = await page.evaluate(async () => {
          const loaded = await document.fonts.load("16px Geist", "Anubis");
          const rules = [...document.styleSheets].flatMap((sheet) =>
            [...sheet.cssRules].filter(
              (rule) => rule instanceof CSSFontFaceRule,
            ),
          );
          return {
            loaded: loaded.some((face) => face.status === "loaded"),
            embedded: rules.some((rule) =>
              rule.style.getPropertyValue("src").includes("data:font/woff2"),
            ),
          };
        });
        assert(faces.loaded && faces.embedded, "embedded font did not load");
      });
    try {
      const [worker, locale, stylesheet] = await Promise.all([
        ...assets,
        proofRequest,
        challenge,
      ]);
      for (const response of [worker, locale, stylesheet]) {
        assert.equal(response.status(), 200, pathname(response.url()));
      }
    } catch (error) {
      const paths = [...observed].slice(0, 20);
      throw new Error(
        `${error.message}\nObserved paths: ${JSON.stringify(paths)}`,
        { cause: error },
      );
    }
  } finally {
    await browser.close();
  }
}

challengeAssets().catch((error) => {
  console.error(error.message);
  process.exitCode = 1;
});
