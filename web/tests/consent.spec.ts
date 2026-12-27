import { createHash } from "node:crypto";

import { expect, test } from "@playwright/test";

import { consentVersion } from "../src/api/endpoints";
import english from "../src/locale-en";
import chinese from "../src/locale-zh-tw";
import { consent } from "../src/privacy/consent";
import { withNames } from "../src/privacy/names";
import { newAttempt } from "../src/search/attempt";
import {
  startVerification,
  takeVerificationText,
} from "../src/search/verification";
import versions from "./consent-versions.json" with { type: "json" };

// People agree to these words, and each record names the version that they
// read. So other words need another version, also if they mean the same.
const pages = {
  "zh-TW": { panel: chinese("site", "title"), details: consent["zh-TW"] },
  en: { panel: english("site", "title"), details: consent.en },
};

for (const [locale, { panel, details }] of Object.entries(pages))
  test(`the words of the consent belong to ${consentVersion} in ${locale}`, () => {
    const operator = "{operator}";
    const { purpose, contents, included, leftOut } = details(operator);
    const words = [
      panel.traceSummary(operator),
      panel.traceRetention("{period}"),
      panel.traceWarning,
      panel.traceConsent,
      purpose,
      contents,
      included,
      leftOut,
    ];
    const hash = createHash("sha256")
      .update(JSON.stringify(words))
      .digest("hex");
    expect(
      hash,
      "The words have changed. Give them a new version in the server and here.",
    ).toBe(versions[consentVersion][locale as keyof typeof pages]);
  });

test("a Chinese name of the operator has no spaces beside it", () => {
  const operator = "範例研究室";
  const { panel, details } = pages["zh-TW"];
  for (const words of [
    panel.traceSummary(operator),
    details(operator).purpose,
    panel.traceSummary(),
  ])
    expect(words).toMatch(/^勾選後，\p{Script=Han}+會另外保存/u);
  expect(panel.traceSummary("Example Lab")).toContain(
    "，Example Lab 會另外保存",
  );
  expect(withNames`本網站由 ${"研究室 A"} 經營。`).toBe(
    "本網站由研究室 A 經營。",
  );
  expect(withNames`本網站由 ${"A 研究室"} 經營。`).toBe(
    "本網站由 A 研究室經營。",
  );
});

test("a replay keeps the original choice even after consent changes", () => {
  const saved = new Map<string, string>();
  const storage = {
    getItem: (key: string) => saved.get(key) ?? null,
    setItem: (key: string, value: string) => saved.set(key, value),
    removeItem: (key: string) => saved.delete(key),
  };
  const globals = {
    sessionStorage: storage,
    localStorage: storage,
    location: { pathname: "/", search: "", replace: () => {} },
    window: { location: { replace: () => {} } },
  };
  const previous = Object.getOwnPropertyDescriptors(globalThis);
  try {
    for (const [key, value] of Object.entries(globals))
      Object.defineProperty(globalThis, key, { value, configurable: true });
    for (const capture of [false, true]) {
      const question = { query: "water", capture };
      expect(startVerification(false, question)).toBe("leaving");
      const replay = takeVerificationText();
      if (!replay || !("query" in replay)) throw new Error("missing replay");
      expect(newAttempt(replay.query, [], { replay }, !capture)).toMatchObject({
        capture,
      });
      if (capture) {
        const key = "depositar.verification.query";
        const earlier = { ...replay, consentVersion: "search-trace-v3" };
        saved.set(key, JSON.stringify(earlier));
        expect(takeVerificationText()).toMatchObject({
          query: question.query,
          capture: false,
        });
      }
    }
  } finally {
    for (const key of Object.keys(globals)) {
      if (previous[key]) Object.defineProperty(globalThis, key, previous[key]);
      else Reflect.deleteProperty(globalThis, key);
    }
  }
});
