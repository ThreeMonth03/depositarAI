const { test, beforeEach } = require("node:test");
const assert = require("node:assert/strict");
const crypto = require("node:crypto");
const vm = require("node:vm");

let now;
let delay;
class Shared {
  entries = new Map();

  get(key) {
    now += delay;
    const entry = this.entries.get(key);
    if (entry && entry.until > now) return entry.value;
    this.entries.delete(key);
    return undefined;
  }

  add(key, value, timeout = 86400000) {
    if (this.get(key) !== undefined) return false;
    this.entries.set(key, { value, until: now + timeout });
    return true;
  }

  incr(key, delta, init, timeout) {
    if (this.get(key) === undefined) this.add(key, init, timeout);
    const entry = this.entries.get(key);
    if (timeout !== undefined) entry.until = now + timeout;
    return (entry.value += delta);
  }
}

let policy;
let published;
beforeEach(() => {
  now = 0;
  delay = 0;
  published = [];
  const shared = Object.fromEntries(
    [
      "audit_keys",
      "abuse_blocks",
      "abuse_counts",
      "abuse_samples",
      "abuse_log_budget",
      "defense_counts",
    ].map((name) => [name, new Shared()]),
  );
  const source = process.env.DEPOSITAR_TEST_POLICY.replace(
    'import hashes from "crypto";',
    "",
  )
    .replace('import fs from "fs";', "")
    .replace("export default", "policy =");
  const context = {
    Date: { now: () => now },
    Buffer,
    crypto: crypto.webcrypto,
    hashes: crypto,
    ngx: { shared },
    fs: {
      appendFileSync: (path, text) => {
        assert.equal(path, "/dev/stdout");
        published = text.trim().split("\n").map(JSON.parse);
      },
    },
    policy: null,
  };
  vm.runInNewContext(source, context);
  policy = context.policy;
});

function request(responses = {}, { source = 1, exempt = false } = {}) {
  const r = {
    status: responses.status ?? 429,
    rawVariables: {
      binary_remote_addr: Buffer.isBuffer(source)
        ? source
        : Buffer.from([0, 0, 0, source]),
    },
    variables: {
      abuse_exempt: exempt ? "1" : "0",
      entry_route: "@search",
      entry_pass_token: "a.b.signature",
      audit_check_event: "challenge",
      ...responses,
    },
  };
  const retry = Number(policy.blocked(r));
  if (retry) r.variables.abuse_rejected = "1";
  const rule = policy.record(r);
  r.variables.abuse_rule = rule;
  return {
    retry,
    rule,
    kept: Number(policy.sampled(r)),
    subject: rule ? policy.subject(r) : "",
  };
}

const limited = { limit_req_status: "REJECTED", audit_check_event: "" };
const fingerprint = "a".repeat(32);
const successfulTurn = {
  status: 200,
  audit_route: "turn",
  upstream_http_x_depositar_turn_signal: fingerprint,
};
const challengeId = "00000000-0000-7000-8000-000000000001";
const proof = {
  entry_anubis_endpoint: "2",
  http_cookie: "techaro.lol-anubis-cookie-verification=" + challengeId,
  arg_id: challengeId,
};
const cases = [
  [
    "challenge",
    12,
    { ...proof, audit_event: "challenge_rejected", upstream_status: "403" },
  ],
  ["invalid_pass", 12, { audit_check_event: "challenge_failed" }],
  ["quota", 12, { upstream_http_x_depositar_admission: "individual_quota" }],
  [
    "unsafe_refusal",
    5,
    { ...successfulTurn, upstream_http_x_depositar_turn_signal: "unsafe" },
  ],
];

test("aggregate counts include requests discarded by the sampler", () => {
  const kept = Array.from({ length: 65 }, () => request(limited).kept);
  assert.deepEqual(kept.filter(Boolean), [1, 33, 65]);
  request({ ...limited, audit_route: "health" });
  request({
    audit_event: "challenge",
    entry_anubis_call: "1",
    upstream_status: "403",
  });
  request({ audit_event: "challenge_passed" });
  request({ audit_event: "challenge_rejected" });
  request({ audit_check_event: "challenge_failed" });
  request({ upstream_http_x_depositar_admission: "rate_limit" });
  request({ audit_event: "challenge_retry" });
  request({ audit_event: "challenge_error", upstream_status: "500" });
  request({ audit_event: "rate_limit", entry_anubis_call: "2" });
  request({ audit_event: "rate_limit" });
  request({ audit_event: "unavailable", status: 502, upstream_status: "502" });
  request({ audit_event: "unavailable", status: 503, upstream_status: "503" });
  request({
    audit_event: "unavailable",
    upstream_http_x_request_id: "fixture",
  });
  policy.publishCounts();
  const counts = Object.fromEntries(
    published.map(({ event, defense, total, ...rest }) => {
      assert.equal(event, "defense_count");
      assert.deepEqual(rest, {});
      return [defense, total];
    }),
  );
  assert.deepEqual(counts, {
    edge_rate: 65,
    blocked_requests: 0,
    challenge_failed: 1,
    challenge_issued: 1,
    challenge_passed: 1,
    challenge_rejected: 1,
    challenge_retry: 1,
    challenge_error: 1,
    anubis_rate: 1,
    edge_unavailable: 1,
  });
});

for (const [rule, hits, response] of cases) {
  test(
    rule + " records one block and isolates credentials until expiry",
    () => {
      const allowed = {
        ...response,
        entry_pass_token: "a.b.other-signature",
        http_cookie: "",
      };
      for (let index = 1; index < hits; index++) {
        now += 200;
        assert.equal(request(response).rule, "");
      }
      const decision = request(response);
      assert.equal(decision.rule, rule);
      assert.match(decision.subject, /^[a-f0-9]{32}$/);
      assert.ok(decision.kept);
      assert.equal(request(response).retry, 600);
      assert.equal(request(allowed).retry, 0);
      assert.equal(request(response, { source: 2 }).retry, 0);
      assert.equal(request(response, { exempt: true }).retry, 0);
      now += 599000;
      assert.equal(request(response).retry, 1);
      now += 1000;
      assert.equal(request(response).retry, 0);
    },
  );
}

test("a mapped IPv4 address shares the original visitor's block", () => {
  const response = { audit_check_event: "challenge_failed" };
  for (let hit = 0; hit < 12; hit++) request(response);
  const source = Buffer.from("00000000000000000000ffff00000001", "hex");
  assert.equal(request(response, { source }).retry, 600);
});

test("a block counts from the start of the request that caused it", () => {
  const response = { audit_check_event: "challenge_failed" };
  for (let hit = 1; hit < 12; hit++) request(response);
  // Let every zone read take a second. The rule check starts after one read.
  delay = 1000;
  request(response);
  delay = 0;
  now = 5000;
  assert.equal(request(response).retry, 596);
});

test("successful searches may alert without blocking any credential", () => {
  for (let index = 0; index < 40; index++) {
    now = index * 1000;
    assert.equal(
      request({
        ...successfulTurn,
        entry_pass_token: "a.b." + index,
      }).rule,
      "",
    );
    const result = request(successfulTurn);
    assert.equal(result.rule, index === 7 ? "repeated_query" : "");
    assert.equal(result.retry, 0);
  }
});

test("shared admission failures and ordinary challenge retries cannot block", () => {
  for (let index = 0; index < 50; index++) {
    for (const response of [
      limited,
      { limit_conn_status: "REJECTED", audit_check_event: "" },
      { upstream_http_x_depositar_admission: "rate_limit" },
      { upstream_http_x_depositar_admission: "global_quota" },
      { upstream_http_x_depositar_admission: "network_quota" },
      { status: 503, audit_event: "challenge_error" },
      { audit_check_event: "challenge_failed", entry_pass_token: "" },
      { ...proof, audit_event: "challenge_retry" },
      { ...cases[0][2], http_cookie: "" },
    ]) {
      const result = request(response);
      assert.equal(result.rule, "");
      assert.equal(result.retry, 0);
    }
  }
  assert.equal(request().retry, 0);
});

test("samples persist counts and bound the aggregate flood output", () => {
  const samples = [];
  for (let index = 0; index < 150; index++) {
    const result = request(limited);
    if (result.kept) samples.push(result.kept);
  }
  assert.deepEqual(samples, [1, 33, 65, 97, 129]);
  const distributed = Array.from(
    { length: 150 },
    (_, index) => request(limited, { source: index + 2 }).kept,
  );
  assert.ok(distributed.filter(Boolean).length <= 120);
});
