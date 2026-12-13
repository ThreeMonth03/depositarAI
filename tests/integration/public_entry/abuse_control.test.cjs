const { test, beforeEach } = require("node:test");
const assert = require("node:assert/strict");
const crypto = require("node:crypto");
const vm = require("node:vm");

let now;
class Shared {
    entries = new Map();

    get(key) {
        const entry = this.entries.get(key);
        if (entry && entry.until > now) return entry.value;
        this.entries.delete(key);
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
        return entry.value += delta;
    }
}

let policy;
beforeEach(() => {
    now = 0;
    const shared = Object.fromEntries([
        "audit_keys", "abuse_blocks", "abuse_counts", "abuse_samples", "abuse_log_budget",
    ].map((name) => [name, new Shared()]));
    const source = process.env.DEPOSITAR_TEST_POLICY
        .replace('import hashes from "crypto";', "")
        .replace("export default", "policy =");
    const context = {
        Date: { now: () => now },
        Buffer, crypto: crypto.webcrypto, hashes: crypto, ngx: { shared },
        policy: null,
    };
    vm.runInNewContext(source, context);
    policy = context.policy;
});

function request(responses = {}, { source = 1, exempt = false } = {}) {
    const r = {
        status: responses.status ?? 429,
        rawVariables: { binary_remote_addr: Buffer.from([0, 0, 0, source]) },
        variables: { abuse_exempt: exempt ? "1" : "0", ...responses },
    };
    const retry = Number(policy.blocked(r));
    if (retry) r.variables.abuse_rejected = "1";
    const rule = policy.record(r);
    r.variables.abuse_rule = rule;
    return {
        retry, rule, kept: Number(policy.sampled(r)),
        subject: rule ? policy.subject(r) : "",
    };
}

const fingerprint = "a".repeat(32);
const cases = [
    ["burst", 20, { limit_req_status: "REJECTED" }],
    ["challenge", 12, { audit_event: "challenge_rejected" }],
    ["challenge", 12, { audit_check_event: "challenge_failed", abuse_same_origin: "1" }],
    ["quota", 12, { upstream_http_x_depositar_admission: "client_quota" }],
    ["repeated_query", 8,
        { status: 200, audit_route: "turn", upstream_http_x_depositar_turn_signal: fingerprint }],
    ["unsafe_refusal", 5,
        { status: 200, audit_route: "turn", upstream_http_x_depositar_turn_signal: "unsafe" }],
];

for (const [rule, hits, response] of cases) {
    test(`${rule} records one block, isolates sources and expires`, () => {
        for (let index = 1; index < hits; index++) {
            now += 200;
            assert.equal(request(response).rule, "");
        }
        const decision = request(response);
        assert.equal(decision.rule, rule);
        assert.match(decision.subject, /^[a-f0-9]{32}$/);
        assert.ok(decision.kept);
        assert.equal(request().retry, 600);
        assert.equal(request(response, { source: 2 }).retry, 0);
        now += 599000;
        assert.equal(request(response).retry, 1);
        now += 1000;
        assert.equal(request().retry, 0);
    });
}

test("paced and allowlisted visitors incur no temporary block", () => {
    for (let index = 0; index < 40; index++) {
        now = index * 30000;
        const result = request(cases[index < 20 ? 4 : 3][2]);
        assert.equal(result.rule, "");
        assert.equal(result.retry, 0);
    }
    for (let index = 0; index < 50; index++) {
        assert.equal(request(cases[0][2], { exempt: true }).rule, "");
    }
});

test("shared quota, service errors and cross-origin missing proofs cannot ban", () => {
    for (let index = 0; index < 50; index++) {
        for (const response of [
            { upstream_http_x_depositar_admission: "global_quota" },
            { status: 503, audit_event: "challenge_error" },
            { audit_check_event: "challenge_failed", abuse_same_origin: "0" },
            { status: 429, audit_route: "turn", upstream_http_x_depositar_turn_signal: "unsafe" },
        ]) assert.equal(request(response).rule, "");
    }
    assert.equal(request().retry, 0);
});

test("samples persist counts and bound the aggregate flood output", () => {
    const limited = cases[0][2];
    const samples = [];
    for (let index = 0; index < 150; index++) {
        const result = request(limited);
        if (result.kept && result.retry) samples.push(result.kept);
    }
    assert.deepEqual(samples, [1, 33, 65, 97, 129]);
    const distributed = Array.from({ length: 150 }, (_, index) => (
        request(limited, { source: index + 2 }).kept
    ));
    assert.ok(distributed.filter(Boolean).length <= 120);
});
