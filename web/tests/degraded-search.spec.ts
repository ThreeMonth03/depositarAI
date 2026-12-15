import { expect, test } from "@playwright/test";
import type { Page } from "@playwright/test";

// The CI fixture holds the only search slot for six seconds while it answers
// "佔用名額", and a turn waits at most two seconds for the slot. A turn that
// cannot get the slot uses CPU retrieval. Readable edits can still apply
// conditions, and both the checked and plain results skip the AI overview.
const ORIGIN = { Origin: "http://127.0.0.1:8080" };

async function ask(page: Page, query: string) {
  await page.getByRole("textbox", { name: "搜尋或追問" }).fill(query);
  await page.getByRole("button", { name: "送出搜尋" }).click();
  await expect(page.getByRole("textbox", { name: "搜尋或追問" })).toBeEnabled({
    timeout: 15_000,
  });
}

function overview(page: Page) {
  return page.locator(".results").last().getByRole("region", {
    name: "AI 摘要",
  });
}

for (const scenario of [
  {
    name: "applies a readable format edit on a full queue",
    query: "只要 CSV",
    status: "ok",
    nextConditions: ["資料涵蓋與 2024 年重疊", "至少列有 CSV"],
  },
  {
    name: "keeps the last search on a full queue with an unresolved reference",
    query: "改回上一版",
    status: "degraded",
    nextConditions: ["資料涵蓋與 2024 年重疊"],
  },
]) {
  test(scenario.name, async ({ page, request }) => {
    const overviews: string[] = [];
    page.on("request", (sent) => {
      if (new URL(sent.url()).pathname === "/api/overview")
        overviews.push(sent.url());
    });
    await page.goto("/");
    await ask(page, "颱風路徑");
    await expect(overview(page)).toContainText("颱風路徑");
    expect(overviews).toHaveLength(1);

    // Another visitor's search takes the only slot.
    const session = await request.post("/api/session", {
      headers: ORIGIN,
      data: {},
    });
    expect(session.status()).toBe(200);
    const { token } = await session.json();
    const holder = request.post("/api/turn", {
      headers: { ...ORIGIN, Authorization: `Bearer ${token}` },
      data: { query: "佔用名額", version: 0 },
      timeout: 20_000,
    });
    await page.waitForTimeout(1_000);

    const response = page.waitForResponse("**/api/turn");
    await ask(page, scenario.query);
    const { result } = await (await response).json();
    expect(result.status).toBe(scenario.status);
    expect(result.state.topic).toBe("颱風路徑");
    expect(result.search.relevant_count).toBeNull();

    const latest = page.locator(".results").last();
    const applied = latest.locator(".conditions .applied-item");
    if (scenario.status === "ok") {
      await expect(applied).toHaveText("至少列有 CSV");
      expect(result.state.formats.include).toEqual(["CSV"]);
    } else {
      await expect(applied).toHaveCount(0);
      const plain = latest.locator(".condition-notice");
      const about = plain.getByText("關於這次結果", { exact: true });
      await expect(about).toBeVisible();
      await about.click();
      await expect(plain).toContainText("下次搜尋沿用：颱風路徑");
      await expect(plain).toContainText("未套用的條件：改回上一版");
      await page.screenshot({
        path: "test-results/degraded-search.png",
        fullPage: true,
      });
    }
    await expect(latest.locator(".result-card")).not.toHaveCount(0);
    await expect(overview(page)).toHaveCount(0);
    expect(overviews).toHaveLength(1);

    const held = await holder;
    expect(held.status()).toBe(200);
    expect((await held.json()).result.status).toBe("ok");

    await ask(page, "2024");
    await expect(
      page.locator(".results").last().locator(".conditions .applied-item"),
    ).toHaveText(scenario.nextConditions);
  });
}
