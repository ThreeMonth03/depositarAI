import { createHash } from "node:crypto";

import { expect, test } from "@playwright/test";

import english from "../src/locale-en";
import chinese from "../src/locale-zh-tw";
import { consent } from "../src/privacy/consent";
import versions from "./consent-versions.json" with { type: "json" };

// People agree to these words, and each record names the version that they
// read. So other words need another version, also if they mean the same.
const current = "search-trace-v3";
const pages = {
  "zh-TW": { panel: chinese("site"), details: consent["zh-TW"] },
  en: { panel: english("site"), details: consent.en },
};

for (const [locale, { panel, details }] of Object.entries(pages))
  test(`the words of the consent belong to ${current} in ${locale}`, () => {
    const words = [
      panel.traceSummary,
      panel.traceRetention("{period}"),
      panel.traceWarning,
      panel.traceConsent,
      details.purpose,
      details.contents,
      details.included,
      details.leftOut,
    ];
    const hash = createHash("sha256")
      .update(JSON.stringify(words))
      .digest("hex");
    expect(
      hash,
      "The words have changed. Give them a new version in the server and here.",
    ).toBe(versions[current][locale as keyof typeof pages]);
  });
