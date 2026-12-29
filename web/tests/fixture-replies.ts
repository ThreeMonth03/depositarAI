import { randomBytes } from "node:crypto";
import { readFileSync } from "node:fs";

import { expect, type Page, type Route } from "@playwright/test";
import Ajv from "ajv/dist/2020.js";
import addFormats from "ajv-formats";

import {
  decodeOverview,
  decodeReply,
  overviewSources,
} from "../src/api/decode-replies";
import type { Access, Reply } from "../src/api/endpoints";
import type { PublicOverviewReply } from "../src/generated/public-types";
import {
  isPublicAccess,
  isPublicSession,
} from "../src/generated/public-validators.mjs";
import { newSession, privateAccess } from "./access-fixture";

// The page's generated validators deliberately accept future fields.
const schema = JSON.parse(
  readFileSync(
    new URL("../src/generated/public-schema.json", import.meta.url),
    "utf8",
  ),
);
const ajv = addFormats(new Ajv({ inlineRefs: false }));
ajv.addSchema(schema, "public");

function wire(name: string, value: unknown, expectedPath?: string) {
  const json: unknown = JSON.parse(JSON.stringify(value));
  const validate = ajv.getSchema("public#/$defs/" + name)!;
  if (validate(json)) {
    if (expectedPath) throw new Error("Expected a fault at " + expectedPath);
  } else if (
    !expectedPath ||
    !validate.errors?.some(
      ({ instancePath }) =>
        instancePath === expectedPath && instancePath !== "",
    )
  ) {
    throw new Error(name + " " + ajv.errorsText(validate.errors));
  }
  return json;
}

export function busy(route: Route, code = "busy", seconds = 1) {
  return route.fulfill({
    status: 429,
    headers: { "Retry-After": String(seconds) },
    contentType: "application/json",
    body: JSON.stringify({ error: { code } }),
  });
}

export function sendAccess(route: Route, access: unknown) {
  const json = wire("PublicAccess", access);
  if (!isPublicAccess(json)) throw new Error("Invalid access reply");
  return route.fulfill({ json });
}

/** Answer every access check of the page like this. */
export function serveAccess(page: Page, access: Access = privateAccess) {
  return page.route("**/api/access", (route) => sendAccess(route, access));
}

export function sendSession(route: Route, session: unknown) {
  const json = wire("PublicSession", session);
  if (!isPublicSession(json)) throw new Error("Invalid session reply");
  return route.fulfill({ json });
}

const issued = new WeakMap<Page, Map<number, Reply>>();

function matchesCard(turn: Reply, data: Record<string, unknown>) {
  const { rank, dataset_id, proof } = data;
  if (typeof rank !== "number" || !Number.isInteger(rank)) return false;
  const card = turn.result.search?.cards[rank - 1];
  return (
    Object.keys(data).length === 5 &&
    card?.dataset_id === dataset_id &&
    turn.interaction?.cards[rank - 1] === proof
  );
}

function matches(turn: Reply, data: Record<string, unknown>) {
  const { action, proof } = data;
  if (!turn.interaction || typeof proof !== "string") return false;
  if (action === "helpful" || action === "not_helpful")
    return Object.keys(data).length === 3 && proof === turn.interaction.answer;
  return (
    (action === "result_click" || action === "not_relevant") &&
    matchesCard(turn, data)
  );
}

export function interactions(page: Page) {
  const turns = new Map<number, Reply>();
  issued.set(page, turns);
  return (route: Route) => {
    const data = route.request().postDataJSON();
    const turn = turns.get(data?.version);
    if (turn && matches(turn, data)) return route.fulfill({ status: 204 });
    return route.fulfill({
      status: 422,
      json: { error: { code: "invalid_request" } },
    });
  };
}

export function proofs(cards: number) {
  const proof = () => randomBytes(16).toString("hex");
  return { answer: proof(), cards: Array.from({ length: cards }, proof) };
}

function checkTargets(turn: Reply) {
  const cards = turn.result.search?.cards ?? [];
  if (new Set(cards.map((card) => card.dataset_id)).size !== cards.length)
    throw new Error("Repeated dataset ID");
  const target = turn.interaction;
  if (
    target &&
    new Set([target.answer, ...target.cards]).size !== cards.length + 1
  )
    throw new Error("Repeated interaction proof");
}

function readTurn(route: Route, json: unknown) {
  const request = route.request();
  // A lookup has no body: its header names the turn as [v2:]VERSION:ID.
  const version =
    request.method() === "GET"
      ? Number(request.headers()["x-search-turn"].split(":").at(-2))
      : request.postDataJSON().version;
  const turn = decodeReply(json, { ...newSession, version });
  checkTargets(turn);
  return turn;
}

export async function sendTurn(
  route: Route,
  body: Reply,
  headers?: Record<string, string>,
) {
  const json = wire("PublicTurnReply", body);
  const turn = readTurn(route, json);
  if (body.interaction && !turn.interaction)
    throw new Error("The page discarded the interaction proofs");
  issued.get(route.request().frame().page())?.set(turn.version, turn);
  await route.fulfill({ json, headers });
}

// A page opened before an upgrade ignores an unfamiliar note condition.
export function sendFutureNote(route: Route, body: Reply, card: number) {
  const path = `/result/search/cards/${card}/notes/0/condition`;
  const json = wire("PublicTurnReply", body, path);
  const turn = readTurn(route, json);
  issued.get(route.request().frame().page())?.set(turn.version, turn);
  return route.fulfill({ json });
}

export function sendDamagedResourceContext(
  route: Route,
  body: Reply,
  fault: string,
) {
  const json: unknown = JSON.parse(JSON.stringify(body));
  const validate = ajv.getSchema("public#/$defs/PublicTurnReply")!;
  if (!validate(json)) {
    expect(validate.errors, fault).toEqual(
      expect.arrayContaining([
        expect.objectContaining({
          instancePath: expect.stringContaining("/result/search/cards/0"),
        }),
      ]),
    );
  }
  expect(() => readTurn(route, json), fault).toThrow("invalid_turn_response");
  return route.fulfill({ json });
}

export function sendOverview(route: Route, body: PublicOverviewReply) {
  const request = route.request();
  const { version } = request.postDataJSON();
  const turn = issued.get(request.frame().page())?.get(version);
  const json = wire("PublicOverviewReply", body);
  decodeOverview(
    json,
    version,
    overviewSources(turn?.result.search ?? null),
    "en",
  );
  return route.fulfill({ json });
}
