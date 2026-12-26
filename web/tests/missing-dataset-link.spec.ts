import { expect, test } from "@playwright/test";

import { getMessages } from "../src/locale";
import { missingDatasetLink } from "../src/search/missing-dataset-link";
import { results } from "./english-fixture";

test("a missing dataset report carries only the catalog version", () => {
  const data_version = "data-" + "a".repeat(24);
  const email = ["help+data", "example.test"].join("@");
  const weak = { ...results({ data_version, relevant_count: 0 }).search! };
  const empty = { ...weak, cards: [], relevant_count: null };
  for (const list of [empty, weak]) {
    const link = missingDatasetLink(list, email);
    expect(link).toBeDefined();
    const url = new URL(link!);
    expect(url.protocol).toBe("mailto:");
    expect(decodeURIComponent(url.pathname)).toBe(email);
    expect([...url.searchParams]).toEqual([
      ["subject", getMessages().missingDatasetSubject],
      ["body", getMessages().catalogVersion(data_version)],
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
