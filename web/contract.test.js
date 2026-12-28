import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import Ajv from "ajv/dist/2020.js";
import addFormats from "ajv-formats";

import {
  isPublicCommittedTurn,
  isPublicSessionStatus,
  isPublicTurnReply,
} from "./src/generated/public-validators.mjs";

const reply = JSON.parse(readFileSync(0, "utf8"));

test("contract 35 accepts a turn with every optional card field", () => {
  // turn-35.json is the saved schema of a reply in contract 35. Never change it:
  // a page that a visitor left open since then reads the replies of today.
  const schema = JSON.parse(readFileSync("turn-35.json", "utf8"));
  const validate = new Ajv({ allErrors: true }).compile(schema);
  assert.ok(validate(reply), JSON.stringify(validate.errors));
  assert.deepEqual(reply.result.search.cards[0].presentation.summary, {
    source: "resource_description",
    text: "Water levels",
  });
});

test("a full reply stays distinct from the short recovery replies", () => {
  const committed = { status: "committed", version: 1 };
  const session = { trace: null };
  assert.ok(isPublicCommittedTurn(committed));
  assert.ok(isPublicSessionStatus(session));
  assert.ok(isPublicTurnReply({ ...reply, ...committed }));
  assert.equal(isPublicCommittedTurn({ ...reply, ...committed }), false);
  assert.equal(isPublicSessionStatus({ ...reply, ...session }), false);
  assert.equal(isPublicTurnReply({ ...reply, result: null }), false);
});

test("a filtered turn checks the format explanation on its card", () => {
  const schema = JSON.parse(
    readFileSync("src/generated/public-schema.json", "utf8"),
  );
  const ajv = addFormats(new Ajv({ inlineRefs: false }));
  ajv.addSchema(schema, "public");
  const strict = ajv.getSchema("public#/$defs/PublicTurnReply");
  const turn = structuredClone(reply);
  const { search, state } = turn.result;
  const [card] = search.cards;
  const read = { name: "", reason: "read", format: "CSV" };
  const conflict = {
    name: "x".repeat(160),
    reason: "conflict",
    format: "CSV",
    declared: "XLSX",
  };
  const archive = {
    name: "levels.zip",
    reason: "archive",
    format: "ZIP",
    declared: "CSV",
  };
  delete card.format_match;
  assert.ok(strict(turn));
  assert.ok(isPublicTurnReply(turn));
  for (const match of [read, conflict, archive]) {
    card.format_match = match;
    for (const group of [state, search.applied_conditions]) {
      group.formats.include = [match.format];
    }
    assert.ok(strict(turn), JSON.stringify(strict.errors));
    assert.ok(isPublicTurnReply(turn), match.reason);
  }

  for (const bad of [
    { reason: "read", format: "CSV" },
    { name: "levels", format: "CSV" },
    { name: "levels", reason: "read" },
    { ...read, reason: "guess" },
    { ...read, name: "x".repeat(161) },
    { ...read, name: null },
    { ...read, format: "csv" },
    { ...read, format: "" },
    { ...read, format: "X".repeat(13) },
    { ...conflict, declared: "xlsx" },
    { ...conflict, declared: "X-LS" },
    null,
  ]) {
    card.format_match = bad;
    assert.equal(strict(turn), false, JSON.stringify(bad));
    assert.equal(isPublicTurnReply(turn), false, JSON.stringify(bad));
  }

  // An older open page ignores fields introduced by a newer server.
  card.format_match = { ...read, extra: true };
  assert.equal(strict(turn), false);
  assert.ok(isPublicTurnReply(turn));
});
