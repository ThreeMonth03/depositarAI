import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import Ajv from "ajv/dist/2020.js";

test("contract 35 accepts a turn with every optional card field", () => {
  // PublicTurnReply and its references from the generated schema on 75dbfd16.
  const schema = JSON.parse(readFileSync("turn-35.json", "utf8"));
  const validate = new Ajv({ allErrors: true }).compile(schema);
  const reply = JSON.parse(readFileSync(0, "utf8"));
  assert.ok(validate(reply), JSON.stringify(validate.errors));
  assert.deepEqual(reply.result.search.cards[0].presentation.summary, {
    source: "resource_description",
    text: "Water levels",
  });
});
