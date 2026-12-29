import { expect, test } from "@playwright/test";

import { getMessages } from "../src/locale";
import en from "../src/locale-en";
import zhTW from "../src/locale-zh-tw";
import { missingDatasetLink } from "../src/search/missing-dataset-link";
import { privateAccess } from "./access-fixture";
import { ask } from "./ask";
import { fixture, reply, results } from "./english-fixture";
import { serveAccess } from "./fixture-replies";

test("a missing dataset report names the catalog and the search", () => {
  const data_version = "data-" + "a".repeat(24);
  const email = ["help+data", "example.test"].join("@");
  const weak = { ...results({ data_version, relevant_count: 0 }).search! };
  const empty = { ...weak, cards: [], relevant_count: null };
  const m = getMessages();
  // The records are deleted after a time, so the mail can't promise more.
  expect(en("", "").searchReference("")).toContain("while we keep");
  expect(zhTW("", "").searchReference("")).toContain("在紀錄保存期間");
  for (const [list, requestId, reference] of [
    [empty, "0123456789abcdef".repeat(2), "0123456789ab"],
    [weak, undefined, undefined],
  ] as const) {
    const link = missingDatasetLink(list, email, requestId);
    expect(link).toBeDefined();
    const url = new URL(link!);
    expect(url.protocol).toBe("mailto:");
    expect(decodeURIComponent(url.pathname)).toBe(email);
    expect([...url.searchParams]).toEqual([
      ["subject", m.missingDatasetSubject],
      [
        "body",
        m.catalogVersion(data_version) +
          (reference ? "\r\n" + m.searchReference(reference) : ""),
      ],
    ]);
  }
  expect(missingDatasetLink(weak, undefined)).toBeUndefined();
  expect(
    missingDatasetLink(weak, ["a", "example.test?bcc=x"].join("@")),
  ).toBeUndefined();
  expect(
    missingDatasetLink({ ...weak, data_version: undefined }, email),
  ).toBeUndefined();
  expect(
    missingDatasetLink({ ...weak, data_version: "private" }, email),
  ).toBeUndefined();
  expect(
    missingDatasetLink({ ...weak, relevant_count: 1 }, email),
  ).toBeUndefined();
  expect(
    missingDatasetLink({ ...weak, relevant_count: null }, email),
  ).toBeUndefined();
});

for (const omitted of [false, true])
  test(`weaker results ${omitted ? "without a filter don’t " : ""}invite a report`, async ({
    page,
  }) => {
    const list = results({
      data_version: "data-" + "a".repeat(24),
      relevant_count: 0,
    });
    if (omitted)
      list.notices = [
        {
          code: "conditions_omitted",
          params: { labels: [{ kind: "literal", value: "soon" }] },
        },
      ];
    await fixture(page, (route) => reply(route, list));
    await serveAccess(page, {
      ...privateAccess,
      trace_policy: {
        available: false,
        consent_version: "search-trace-v3",
        retention_days: 3,
        operator: {
          name: "Library",
          email: ["help", "example.test"].join("@"),
        },
      },
    });
    await page.goto("/?lang=en");
    await ask(page, "River temperatures");
    const answer = page.locator(".message.assistant");
    await expect(answer.locator(".result-card").first()).toBeVisible();
    await expect(answer.locator('a[href^="mailto:"]')).toHaveCount(
      omitted ? 0 : 1,
    );
  });
