import type { APIRequestContext, Page } from "@playwright/test";
import { expect, test } from "@playwright/test";

async function ask(page: Page, query: string) {
  const composer = page.getByRole("textbox", { name: "搜尋或追問" });
  await composer.fill(query);
  await page.getByRole("button", { name: "送出搜尋" }).click();
  await expect(composer).toBeEnabled({ timeout: 15_000 });
}

/** The fixture holds the sole turn slot for six seconds for this query. */
async function holdSlot(
  page: Page,
  request: APIRequestContext,
  origin: string,
) {
  const headers = { Origin: origin };
  const session = await request.post("/api/session", { headers, data: {} });
  expect(session.status()).toBe(200);
  const { token } = await session.json();
  const holder = request.post("/api/turn", {
    headers: { ...headers, Authorization: `Bearer ${token}` },
    data: { query: "佔用名額", version: 0 },
    timeout: 20_000,
  });
  await page.waitForTimeout(1_000);
  // A function, because an async function would wait for a promise.
  return () => holder;
}

test("a full queue still shows the help numbers", async ({
  page,
  request,
  baseURL,
}) => {
  await page.goto("/");
  await ask(page, "颱風路徑");
  const held = await holdSlot(page, request, baseURL!);
  const response = page.waitForResponse("**/api/turn");
  await ask(page, "自殺率");
  expect((await (await response).json()).result.status).toBe("degraded");
  await expect(page.locator(".help-note")).toHaveCount(1);
  await held();
});

test("a full queue shows one visible notice and names the dropped conditions", async ({
  page,
  request,
  baseURL,
}) => {
  const overviews: string[] = [];
  page.on("request", (sent) => {
    if (new URL(sent.url()).pathname === "/api/overview")
      overviews.push(sent.url());
  });
  await page.goto("/");
  await ask(page, "颱風路徑，2024 年，只要 CSV");
  const latest = page.locator(".results").last();
  await expect(latest.getByRole("region", { name: "AI 摘要" })).toContainText(
    "颱風路徑",
  );
  await expect(latest.locator(".applied-item")).toHaveText([
    "資料涵蓋與 2024 年重疊",
    "至少列有 CSV",
  ]);
  expect(overviews).toHaveLength(1);

  const held = await holdSlot(page, request, baseURL!);
  const response = page.waitForResponse("**/api/turn");
  await ask(page, "找潮間帶藻類, 排除臺南市, 也許 PDF, 2019 年");
  const { result } = await (await response).json();
  expect(result.status).toBe("degraded");
  expect(result.state.time).toBeNull();
  expect(result.state.formats).toBeNull();
  expect(result.search.applied_conditions).toBeNull();
  expect(result.search.relevant_count).toBeNull();

  const notices = latest.locator(".result-notices");
  const notice = notices.locator(".turn-notice");
  await expect(notices.locator(":scope > *")).toHaveCount(1);
  await expect(notice).toBeVisible();
  await expect(notice).toHaveText(result.message.text);
  await expect(notice).toContainText("這則訊息中的條件未套用");
  await expect(notice).toContainText("請使用條件列");
  await expect(latest.locator(".condition-changes")).toHaveText(
    "移除：2024 年、CSV。",
  );
  await expect(
    latest.locator(".place-exclusion-notice, .diagnostics[open]"),
  ).toHaveCount(0);
  await expect(latest.locator(".applied-item")).toHaveCount(0);
  await expect(latest.locator(".result-card").first()).toBeVisible();
  await expect(latest.getByRole("region", { name: "AI 摘要" })).toHaveCount(0);
  expect(overviews).toHaveLength(1);

  expect((await held()).status()).toBe(200);
  const editor = latest.getByRole("group", { name: "調整搜尋條件" });
  await editor.getByRole("button", { name: "時間", exact: true }).click();
  await editor.getByLabel("起始年份").selectOption("2023");
  await editor.getByLabel("結束年份").selectOption("2023");
  const edited = page.waitForResponse("**/api/turn");
  await editor.getByRole("button", { name: "套用", exact: true }).click();
  const typed = (await (await edited).json()).result;
  expect(typed.status).toBe("ok");
  expect(typed.search.applied_conditions.time).toMatchObject({
    start: "2023-01-01",
    end: "2023-12-31",
  });
  expect(typed.search.applied_conditions.formats).toBeNull();
  expect(typed.state.topic).toBe(result.state.topic);
});
