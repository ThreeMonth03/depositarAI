import { readdir, readFile } from "node:fs/promises";

import type { Page } from "@playwright/test";
import { expect, test } from "@playwright/test";

import { newSearch, searchEnded } from "./ask";

// Enable this flow only against the deterministic CPU HTTP fixture.
test.skip(
  process.env.DEPOSITAR_TEST_TRACE_RUNTIME !== "1",
  "Private trace runtime fixture is not enabled.",
);

async function ask(page: Page, query: string) {
  const response = page.waitForResponse(
    (item) =>
      item.url().endsWith("/api/turn") && item.request().method() === "POST",
  );
  const previous = await page.locator(".message.user").count();
  await page.getByRole("textbox", { name: "搜尋或追問" }).fill(query);
  await page.getByRole("button", { name: "送出搜尋" }).click();
  const value = await (await response).json();
  await searchEnded(page, previous + 1);
  return value;
}

test("real BFF consent captures two turns, polls status, withdraws and resets to off", async ({
  page,
}) => {
  const root = process.env.DEPOSITAR_TRACE_FIXTURE_ROOT;
  const requirePending = process.env.DEPOSITAR_TRACE_FIXTURE_PENDING === "1";
  const ids = async () =>
    (await readdir(root!)).filter((name) => /^[a-f0-9]{32}$/.test(name));
  const statuses: { capture_status: string; deletion_status: string }[] = [];
  page.on("response", async (response) => {
    if (
      !response.url().endsWith("/api/session") ||
      response.request().method() !== "GET" ||
      !response.ok()
    )
      return;
    const value = await response.json();
    statuses.push(value.trace);
  });
  await page.goto("/");
  const trigger = page.locator(".trace-choice > summary");
  const openChoice = () =>
    page.locator(".trace-choice:not([open]) > summary").press("Enter");
  const choice = page.getByRole("checkbox", {
    name: "我已了解，並同意提供這次搜尋的紀錄",
  });
  await openChoice();
  await expect(choice).not.toBeChecked();
  await expect(page.locator(".trace-choice")).toContainText("3 天");
  await expect(
    page.getByRole("link", { name: "詳見資料與隱私" }),
  ).toHaveAttribute("href", "/privacy#test-records");
  const ordinary = page.waitForResponse(
    (response) =>
      response.url().endsWith("/api/session") &&
      response.request().method() === "POST",
  );
  await ask(page, "氣候資料");
  const ordinaryResponse = await ordinary;
  expect(ordinaryResponse.request().postDataJSON()).toEqual({});
  const ordinaryTrace = (await ordinaryResponse.json()).trace;
  expect(ordinaryTrace.enabled).toBe(false);
  expect(ordinaryTrace.shared_search_id).toBeNull();
  if (root) expect(await ids()).toEqual([]);

  await newSearch(page).click();
  await openChoice();
  await expect(choice).toBeEnabled();
  await choice.check();
  const consent = page.waitForResponse(
    (response) =>
      response.url().endsWith("/api/session") &&
      response.request().method() === "POST",
  );
  const first = await ask(page, "找 2024 年的氣候資料");
  await openChoice();
  const consentResponse = await consent;
  expect(consentResponse.request().postDataJSON()).toEqual({
    capture: true,
    consent_version: "search-trace-v4",
  });
  const session = await consentResponse.json();
  const identifier = session.trace.shared_search_id;
  expect(identifier).toMatch(/^[a-f0-9]{32}$/);
  expect(identifier).not.toBe(session.token);
  const readStatus = () =>
    page.evaluate(async (token: string) => {
      const response = await fetch("/api/session", {
        method: "GET",
        credentials: "same-origin",
        cache: "no-store",
        redirect: "error",
        headers: { Authorization: `Bearer ${token}` },
      });
      if (!response.ok) throw new Error("fixture_trace_status_unavailable");
      return response.json();
    }, session.token);
  await expect(page.locator(".trace-state")).toContainText(
    "先前提問的紀錄已保存",
  );
  await expect(page.locator(".trace-state")).not.toContainText("沒能保存");
  await trigger.press("Enter");
  const second = await ask(page, "只要 CSV");
  await openChoice();
  await expect(page.locator(".trace-state")).toContainText(
    "先前提問的紀錄已保存",
  );
  expect(first.version).toBe(1);
  expect(second.version).toBe(2);
  expect(second.result.state.topic).toBe(first.result.state.topic);
  // The plan and scores reach the private trace, never the browser.
  for (const reply of [first, second]) {
    expect(reply.result).not.toHaveProperty("plan");
    expect(reply.result).not.toHaveProperty("stage_trace");
    expect(reply.result.search).not.toHaveProperty("rerank_scores");
    expect(reply.result.search).not.toHaveProperty("rerank_replay");
  }
  expect((await readStatus()).trace.capture_status).toBe("captured");
  expect(statuses.some((value) => value.capture_status === "captured")).toBe(
    true,
  );

  if (root) {
    const one = JSON.parse(
      await readFile(`${root}/${identifier}/turn-001.json`, "utf8"),
    );
    const two = JSON.parse(
      await readFile(`${root}/${identifier}/turn-002.json`, "utf8"),
    );
    expect(one.input.query).toBe("找 2024 年的氣候資料");
    expect(two.input.query).toBe("只要 CSV");
    expect(two.state_before).toEqual(one.state_after);
    for (const [event, reply] of [
      [one, first],
      [two, second],
    ]) {
      expect(event.trace_version).toBe(7);
      expect(event.stages.status.Propose).toBe("executed");
      expect(event.stages.status.rerank).toBe("executed");
      expect(event.execution.kind).toBe("condition_edits");
      expect(event.output.state).toEqual(event.state_after);
      expect(event.output.search.relevant_count).toBe(
        reply.result.search.relevant_count,
      );
      const replay = event.output.search.rerank_replay;
      expect(replay.queries[0].text).toBe(event.output.state.topic);
      expect(replay.model_sha256).toMatch(/^[a-f0-9]{64}$/);
      expect(replay.prompt_sha256).toMatch(/^[a-f0-9]{64}$/);
      expect(replay.release_revision).toBe(event.identities.backend_revision);
    }
    expect(one.execution.plan.action).toBe("new_search");
    expect(two.execution.plan.action).toBe("refine");
    expect(two.execution.plan.formats.include.values).toEqual(["CSV"]);
    expect(
      one.output.search.cards.map(
        (card: { dataset_id: string }) => card.dataset_id,
      ),
    ).toEqual(
      first.result.search.cards.map(
        (card: { dataset_id: string }) => card.dataset_id,
      ),
    );
    expect(
      two.output.search.cards.map(
        (card: { dataset_id: string }) => card.dataset_id,
      ),
    ).toEqual(
      second.result.search.cards.map(
        (card: { dataset_id: string }) => card.dataset_id,
      ),
    );
    expect(JSON.stringify([one, two])).not.toContain(session.token);
  }

  const restore = page.getByRole("button", {
    name: /^重新搜尋（算 1 次提問）（第 1 次）：/,
  });
  await expect(restore).toHaveCount(1);
  const withdrawal = page.waitForResponse(
    (response) =>
      response.url().endsWith("/api/session") &&
      response.request().method() === "PATCH",
  );
  await page.getByRole("button", { name: "撤回並刪除紀錄" }).click();
  const withdrawn = await (await withdrawal).json();
  expect(withdrawn.trace.enabled).toBe(false);
  expect(["pending", "complete"]).toContain(withdrawn.trace.deletion_status);
  if (requirePending) {
    expect(withdrawn.trace.deletion_status).toBe("pending");
    await expect(page.locator(".trace-state")).toContainText("還在等候刪除");
  }
  await expect
    .poll(async () => (await readStatus()).trace.deletion_status)
    .toBe("complete");
  await expect(page.locator(".trace-state")).toContainText("紀錄已刪除");
  await expect(page.locator(".restore-search:not(.undo-change)")).toHaveCount(
    0,
  );
  expect(statuses.some((value) => value.deletion_status === "complete")).toBe(
    true,
  );
  if (root) expect(await ids()).not.toContain(identifier);
  await trigger.press("Enter");
  await ask(page, "改成 2024 年");
  if (root) expect(await ids()).not.toContain(identifier);

  const reset = newSearch(page);
  await reset.click();
  await expect(page.locator("button.reset")).toHaveCount(0);
  await openChoice();
  await expect(choice).not.toBeChecked();
  await trigger.click();
  await expect(choice).toBeHidden();
  const fresh = page.waitForResponse(
    (response) =>
      response.url().endsWith("/api/session") &&
      response.request().method() === "POST",
  );
  await ask(page, "新的氣候搜尋");
  const freshResponse = await fresh;
  expect(freshResponse.request().postDataJSON()).toEqual({});
  expect((await freshResponse.json()).trace.enabled).toBe(false);
  if (root) expect(await ids()).toEqual([]);
});

for (const locale of ["en", "zh-TW"] as const) {
  test(`privacy and the opt-in panel agree on the BFF's configured TTL in ${locale}`, async ({
    page,
    request,
  }) => {
    const access = await request.get("/api/access", {
      headers: { Accept: "application/json; depositar-access=3" },
    });
    expect(access.ok()).toBe(true);
    const policy = (await access.json()).trace_policy;
    expect(policy.retention_days).toBe(3);

    await page.goto(`/?lang=${locale}`);
    await page.locator(".trace-choice > summary").click();
    const period = locale === "en" ? "3 days" : "3 天";
    await expect(page.locator(".trace-choice .header-panel")).toContainText(
      period,
    );

    await page.goto(`/privacy?lang=${locale}`);
    await expect(
      page.locator('[data-value="sharedRecordDays"]').first(),
    ).toHaveText(period);
  });
}
