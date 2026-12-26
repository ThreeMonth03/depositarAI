import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import Ajv from "ajv/dist/2020.js";

import {
  isPublicCommittedTurn,
  isPublicSessionStatus,
  isPublicTurnReply,
} from "./src/generated/public-validators.mjs";

const reply = JSON.parse(readFileSync(0, "utf8"));

test("contract 35 accepts a turn with every optional card field", () => {
  // PublicTurnReply and its references from the generated schema on 75dbfd16.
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
