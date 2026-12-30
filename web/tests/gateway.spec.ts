import { expect, test } from "@playwright/test";

import { privateAccess } from "./access-fixture";

function expectSecurityHeaders(
  headers: Record<string, string>,
  cacheControl = "no-store",
) {
  expect(headers["cache-control"]).toBe(cacheControl);
  expect(headers["x-content-type-options"]).toBe("nosniff");
  expect(headers["content-security-policy"]).toContain(
    "frame-ancestors 'none'",
  );
  expect(headers["referrer-policy"]).toBe("no-referrer");
  expect(headers).not.toHaveProperty("access-control-allow-origin");
}

test("localhost leads to the address where searches work", async ({
  request,
}) => {
  const open = (host: string) =>
    request.get("/help?lang=en", { headers: { Host: host }, maxRedirects: 0 });
  const moved = await open("localhost:18083");
  expect(moved.status()).toBe(302);
  expect(moved.headers().location).toBe("http://127.0.0.1:18083/help?lang=en");
  // No other name leads anywhere.
  for (const host of [
    "127.0.0.1:18083",
    "localhost",
    "localhost.example.test:18083",
  ])
    expect((await open(host)).status()).toBe(200);
});

test("concurrent static requests sharing a proxy IP are all served", async ({
  request,
}) => {
  const homepage = await request.get("/");
  expect(homepage.status()).toBe(200);
  const stylesheet = /href="([^"]+\.css)"/.exec(await homepage.text())?.[1];
  expect(stylesheet).toMatch(/^\/assets\//);
  const responses = await Promise.all(
    Array.from({ length: 40 }, () => request.get(stylesheet!)),
  );
  for (const response of responses) {
    expect(response.status()).toBe(200);
    expect(response.headers()["content-type"]).toContain("text/css");
  }
});

test("Nginx serves the homepage and bundled assets", async ({ page }) => {
  const assets: { url: string; status: number }[] = [];
  page.on("response", (response) => {
    if (new URL(response.url()).pathname.startsWith("/assets/"))
      assets.push({ url: response.url(), status: response.status() });
  });
  const response = await page.goto("/");
  expect(response?.status()).toBe(200);
  expectSecurityHeaders(response!.headers());
  await expect(page.getByRole("heading", { level: 1 })).toHaveText(
    "depositar AI",
  );
  const stylesheet = page.locator('link[rel="stylesheet"]');
  const preload = page.locator('link[rel="preload"][as="style"]');
  const href = await stylesheet.getAttribute("href");
  expect(href).toMatch(/^\/assets\//);
  await expect(preload).toHaveAttribute("href", href!);
  expect(
    assets.filter((asset) => new URL(asset.url).pathname === href),
  ).toHaveLength(1);
  expect(assets.every((asset) => asset.status === 200)).toBe(true);
});

test("Nginx serves CSS with GET and HEAD and keeps missing assets unavailable", async ({
  request,
}) => {
  const homepage = await request.get("/");
  expect(homepage.status()).toBe(200);
  const stylesheet = /href="([^"]+\.css)"/.exec(await homepage.text())?.[1];
  expect(stylesheet).toMatch(/^\/assets\//);
  const identity = { "Accept-Encoding": "identity" };
  const css = await request.get(stylesheet!, { headers: identity });
  expect(css.status()).toBe(200);
  expect(css.headers()["content-type"]).toContain("text/css");
  expect(await css.text()).not.toBe("");
  const head = await request.head(stylesheet!, { headers: identity });
  expect(head.status()).toBe(200);
  expect(head.headers()["content-type"]).toContain("text/css");
  expect(head.headers()["content-length"]).toBe(
    css.headers()["content-length"],
  );
  expect(await head.body()).toHaveLength(0);
  const missing = await request.get("/assets/nonexistent.css");
  expect(missing.status()).toBe(404);
  expect(missing.headers()["content-type"]).not.toContain("text/css");
  for (const response of [homepage, missing])
    expectSecurityHeaders(response.headers());
  for (const response of [css, head])
    expectSecurityHeaders(
      response.headers(),
      "public, max-age=31536000, immutable",
    );
});

test("Nginx negotiates gzip for hashed JS and CSS behind a proxy", async ({
  request,
}) => {
  const homepage = await request.get("/");
  const html = await homepage.text();
  const names = html.matchAll(/(?:src|href)="([^"]+\.(?:js|css))"/g);
  const assets = new Set(Array.from(names, ([, name]) => name));
  const compressedTypes = new Set<string>();
  for (const asset of assets) {
    expect(asset).toMatch(/^\/assets\/.+-[\w-]{8}\.(js|css)$/);
    const via = "1.1 fixture";
    const compressed = await request.get(asset, {
      headers: { "Accept-Encoding": "gzip", Via: via },
    });
    const identity = await request.get(asset, {
      headers: { "Accept-Encoding": "identity", Via: via },
    });
    expect(compressed.status()).toBe(200);
    expect(identity.status()).toBe(200);
    // Below 1 KiB, compression saves no packet, so the file comes as it is.
    const isSmall = (await identity.body()).length < 1024;
    expect(compressed.headers()["content-encoding"]).toBe(
      isSmall ? undefined : "gzip",
    );
    expect(identity.headers()["content-encoding"]).toBeUndefined();
    expect(await compressed.body()).toEqual(await identity.body());
    if (!isSmall) compressedTypes.add(asset.split(".").pop()!);
    for (const response of [compressed, identity]) {
      if (!isSmall)
        expect(response.headers().vary?.toLowerCase().split(/,\s*/)).toContain(
          "accept-encoding",
        );
      expectSecurityHeaders(
        response.headers(),
        "public, max-age=31536000, immutable",
      );
    }
    const unchanged = await request.get(asset, {
      headers: { "If-None-Match": identity.headers().etag },
    });
    expect(unchanged.status()).toBe(304);
    expectSecurityHeaders(
      unchanged.headers(),
      "public, max-age=31536000, immutable",
    );
  }
  expect(compressedTypes).toEqual(new Set(["css", "js"]));
});

test("static files reject writes and unsupported methods", async ({
  request,
}) => {
  for (const method of ["POST", "OPTIONS"]) {
    const response = await request.fetch("/index.html", {
      method,
      data: method === "POST" ? "replacement page" : undefined,
    });
    expect(response.status()).toBe(405);
    expect(response.headers().allow).toBe("GET, HEAD");
    expectSecurityHeaders(response.headers());
  }
  const homepage = await request.get("/");
  expect(homepage.status()).toBe(200);
  expect(await homepage.text()).not.toContain("replacement page");
});

test("Nginx rejects traversal and hidden files without serving the app", async ({
  request,
}) => {
  for (const path of [
    "/%2e%2e%2fetc/passwd",
    "/assets/%2e%2e%2f%2e%2e%2fetc/passwd",
    "/.env",
    "/.git/config",
    "/assets/%2e%2e%2f.env",
  ]) {
    const response = await request.get(path);
    expect([400, 404]).toContain(response.status());
    expect(await response.text()).not.toMatch(/root:|<div id="root"/);
    expectSecurityHeaders(response.headers());
  }
});

test("gateway API routes stay distinct from frontend files", async ({
  request,
}) => {
  const health = await request.get("/healthz");
  expect(health.status()).toBe(200);
  expect(await health.json()).toEqual({ status: "ok" });
  const access = await request.get("/api/access", {
    headers: { "X-Depositar-Access-Version": "3" },
  });
  expect(access.status()).toBe(200);
  // The page needs these to ask for the consent, and nothing else. The periods
  // of the logs are only in /trace-policy.json.
  expect(await access.json()).toEqual({
    ...privateAccess,
    // Remove after 2027-03-31: open pages require the old reply fields.
    can_search: true,
    trace_policy: {
      available: true,
      consent_version: "search-trace-v3",
      consent_versions: ["search-trace-v3", "search-trace-v4"],
      notice_version: "search-trace-v3",
      notice_versions: ["search-trace-v3", "search-trace-v4"],
      retention_days: 3,
      operator: { name: "Example Operator", email: "privacy@example.test" },
      deletion_contact: "privacy@example.test",
    },
  });
  const headers = { Origin: new URL(health.url()).origin };
  const session = await request.get("/api/session", { headers });
  expect(session.status()).toBe(401);
  expect(session.headers()["www-authenticate"]).toBe("Bearer");
  const wrongMethod = await request.fetch("/api/turn", {
    method: "OPTIONS",
    headers,
  });
  expect(wrongMethod.status()).toBe(405);
  expect(wrongMethod.headers().allow).toBe("POST");
  expect(await session.json()).toEqual({
    error: { code: "session_required" },
  });
  expect(session.headers()["content-type"]).toContain("application/json");
  for (const path of ["/api/missing", "/api/session/"]) {
    const response = await request.get(path, { headers });
    expect(response.status()).toBe(404);
    expect(await response.text()).not.toContain('<div id="root"');
  }
});

test("website ingress rejects the direct website server diagnostics route", async ({
  request,
  baseURL,
}) => {
  const response = await request.post("/_depositar_operator/api/session", {
    data: {},
    headers: { Origin: baseURL! },
  });
  expect(response.status()).toBe(404);
  expect(await response.text()).not.toMatch(/revision|token/);
});

test("social preview metadata and image are available without JavaScript", async ({
  browser,
  baseURL,
}) => {
  const context = await browser.newContext({
    baseURL,
    javaScriptEnabled: false,
  });
  try {
    const page = await context.newPage();
    const requested: string[] = [];
    page.on("request", (request) => requested.push(request.url()));
    const response = await page.goto("/");
    expect(response?.status()).toBe(200);
    const metadata = {
      "og:title": "depositar AI",
      "og:description": "用一句話尋找公開的研究資料集，也可以接著提問。",
      "og:locale": "zh_TW",
      "og:locale:alternate": "en_US",
      "og:type": "website",
      "og:image:width": "1200",
      "og:image:height": "630",
    };
    for (const [property, value] of Object.entries(metadata)) {
      await expect(
        page.locator(`meta[property="${property}"]`),
      ).toHaveAttribute("content", value);
    }
    await expect(page.locator('meta[name="twitter:card"]')).toHaveAttribute(
      "content",
      "summary_large_image",
    );
    const imageURL = new URL(
      (await page
        .locator('meta[property="og:image"]')
        .getAttribute("content"))!,
    );
    expect(imageURL.protocol).toBe("https:");
    expect(imageURL.host).toBe(new URL(baseURL!).host);
    expect(imageURL.pathname).toBe("/social-preview.png");
    expect(requested.some((url) => url.endsWith(imageURL.pathname))).toBe(
      false,
    );
    const image = await page.request.get(imageURL.pathname);
    expect(image.status()).toBe(200);
    expect(image.headers()["content-type"]).toBe("image/png");
    const png = await image.body();
    expect(png.readUInt32BE(16)).toBe(1200);
    expect(png.readUInt32BE(20)).toBe(630);
  } finally {
    await context.close();
  }
});

test("an unknown page returns a 404 with a way back home", async ({ page }) => {
  const response = await page.goto("/missing-page");
  expect(response?.status()).toBe(404);
  expectSecurityHeaders(response!.headers());
  await expect(page.getByRole("heading")).toHaveText("找不到頁面");
  await expect(
    page.getByRole("link", { name: "Back to depositar AI" }),
  ).toHaveAttribute("href", "/");
});
