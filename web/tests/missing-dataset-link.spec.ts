import { expect, test } from "@playwright/test";

import { getMessages } from "../src/locale";
import en from "../src/locale-en";
import zhTW from "../src/locale-zh-tw";
import { missingDatasetLink } from "../src/search/missing-dataset-link";
import { results } from "./english-fixture";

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
  for (const warning of [
    "file_browse_verification_unavailable",
    "condition_filter_unavailable",
  ] as const) {
    expect(
      missingDatasetLink({ ...empty, warnings: [warning] }, email),
    ).toBeUndefined();
  }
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
