import type { Page, Route } from "@playwright/test";
import { expect, test } from "@playwright/test";

import type { Reply } from "../src/api/endpoints";
import { decodeReply } from "../src/api/turn";
import { newSession } from "./access-fixture";
import { ask } from "./ask";
import { fixture, reply as sendReply, results } from "./english-fixture";
import { proofs, sendTurn } from "./fixture-replies";

test("the last allowed search keeps only matching feedback proofs", () => {
  const session = { ...newSession, version: newSession.max_turns - 1 };
  const result = results();
  const reply = {
    version: session.max_turns,
    context_used: { reference_date: "2026-10-14", timezone: "UTC" },
    result,
  };
  const interaction = proofs(result.search!.cards.length);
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

test("feedback belongs to the exact answer or ranked dataset", async () => {
  const handlers = new Map<string, (route: Route) => Promise<void>>();
  const page = {
    route: (path: string, handler: (route: Route) => Promise<void>) =>
      handlers.set(path, handler),
  } as unknown as Page;
  await fixture(page, (route) => sendReply(route));
  async function post(path: string, data: unknown) {
    let response!: { status?: number; json: Reply };
    const route = {
      request: () => ({
        method: () => "POST",
        headers: () => ({}),
        frame: () => ({ page: () => page }),
        postDataJSON: () => data,
      }),
      fulfill: (value: typeof response) => {
        response = value;
      },
    } as unknown as Route;
    await handlers.get("**/api/" + path)!(route);
    return response;
  }
  await post("access", {});
  await post("session", {});
  const first = (await post("turn", { version: 0 })).json.interaction!;
  await post("overview", { version: 1 });
  const second = (await post("turn", { version: 1 })).json.interaction!;
  const card = {
    action: "not_relevant",
    version: 1,
    dataset_id: "water-1",
    rank: 2,
    proof: first.cards[1],
  };
  const answer = { action: "helpful", version: 1, proof: first.answer };
  for (const valid of [card, answer, { ...card, action: "result_click" }])
    expect((await post("interactions", valid)).status).toBe(204);
  for (const invalid of [
    { ...card, proof: first.cards[0] },
    { ...card, proof: undefined },
    { ...card, rank: 0 },
    { ...card, rank: 3.5 },
    { ...answer, rank: 1 },
    { ...answer, action: "other" },
    { ...card, proof: second.cards[1] },
    { ...card, version: 2 },
    { ...card, rank: 1 },
    { ...card, dataset_id: "water-0" },
    { ...card, proof: first.answer },
    { ...answer, proof: card.proof },
  ])
    expect((await post("interactions", invalid)).status).toBe(422);
});

test("the fixture refuses impossible turns before sending them", async () => {
  let sent = false;
  const route = {
    request: () => ({
      method: () => "POST",
      headers: () => ({ "x-search-turn": `v2:0:${"a".repeat(32)}` }),
      postDataJSON: () => ({ version: 0 }),
    }),
    fulfill: () => {
      sent = true;
    },
  } as unknown as Route;
  const duplicate = results();
  duplicate.search!.cards[1].dataset_id = "water-0";
  const extra = { ...results(), unexpected: true };
  await expect(sendReply(route, extra)).rejects.toThrow(
    "additional properties",
  );
  await expect(
    sendReply(route, results({ relevant_count: 6 })),
  ).rejects.toThrow("invalid_turn_response");
  await expect(sendReply(route, duplicate)).rejects.toThrow(
    "Repeated dataset ID",
  );
  const body = {
    version: 1,
    context_used: { reference_date: "2026-10-14", timezone: "UTC" },
    result: results(),
    interaction: proofs(5),
  };
  body.interaction.cards[1] = body.interaction.cards[0];
  await expect(sendTurn(route, body)).rejects.toThrow(
    "Repeated interaction proof",
  );
  body.interaction.cards.pop();
  await expect(sendTurn(route, body)).rejects.toThrow("discarded");
  expect(sent).toBe(false);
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
