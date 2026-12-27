import type { Page } from "@playwright/test";
import { expect, test } from "@playwright/test";

import { decodeReply } from "../src/api/turn";
import { newSession } from "./access-fixture";
import { ask } from "./ask";
import { results } from "./english-fixture";

test("the last allowed search keeps only matching feedback proofs", () => {
  const session = { ...newSession, version: newSession.max_turns - 1 };
  const result = results();
  const reply = {
    version: session.max_turns,
    context_used: { reference_date: "2026-10-14", timezone: "UTC" },
    result,
  };
  const interaction = {
    answer: "a".repeat(32),
    cards: result.search!.cards.map(() => "b".repeat(32)),
  };
  expect(decodeReply({ ...reply, interaction }, session).interaction).toEqual(
    interaction,
  );
  const short = { ...interaction, cards: interaction.cards.slice(1) };
  expect(
    decodeReply({ ...reply, interaction: short }, session).interaction,
  ).toBeUndefined();
});

test("a distress reply leaves the search version alone", () => {
  const session = { ...newSession, version: 1 };
  const reply = {
    version: 1,
    context_used: { reference_date: "2026-10-14", timezone: "UTC" },
    result: {
      ...results(),
      status: "rejected",
      message: { code: "distress", params: {} },
      search: null,
      timing_ms: {},
    },
  };
  expect(decodeReply(reply, session).version).toBe(1);
  expect(() => decodeReply({ ...reply, version: 2 }, session)).toThrow(
    "invalid_turn_response",
  );
});

test("the page refuses counts beyond the cards it can show", () => {
  const result = results({ relevant_count: 5 });
  const reply = {
    version: 1,
    context_used: { reference_date: "2026-10-14", timezone: "UTC" },
  };
  const read = (value: unknown) =>
    decodeReply({ ...reply, result: value }, newSession);
  expect(read(result).result.search?.relevant_count).toBe(5);
  const search = result.search!;
  const facets = { publisher: [{ value: "Example", count: 6 }] };
  for (const invalid of [
    { ...result, comparison_visible_count: 6 },
    { ...result, search: { ...search, relevant_count: 6 } },
    { ...result, search: { ...search, facets } },
    { ...result, timing_ms: {} },
  ])
    expect(() => read(invalid)).toThrow("invalid_turn_response");
});

test("ask waits for a new question on an idle page", async () => {
  const pending = Promise.withResolvers<void>();
  let count = 1;
  class Locator {
    readonly _apiName = "Locator";
    fill() {}
    click() {}
    async _expect() {
      return { matches: true };
    }
  }
  const questions = Object.assign(new Locator(), {
    count: () => count,
    _expect: async (_name: string, options: { expectedNumber: number }) => {
      expect(options.expectedNumber).toBe(2);
      await pending.promise;
      return { matches: true, received: count };
    },
  });
  const ready = new Locator();
  const page = {
    locator: (selector: string) =>
      selector === ".message.user" ? questions : ready,
    getByRole: () => ({ getByRole: () => ready }),
  } as unknown as Page;
  let early = false;
  const asked = ask(page, "Rivers").then(() => {
    early = count === 1;
  });
  await new Promise<void>((resolve) => setImmediate(resolve));
  count++;
  pending.resolve();
  await asked;
  expect(early).toBe(false);
});
