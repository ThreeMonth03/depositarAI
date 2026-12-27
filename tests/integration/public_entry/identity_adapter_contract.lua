-- Execute the real adapter and response plugin with the pinned OpenResty runtime.
-- Guest cookies live in a recording store here; their real encryption, the
-- edge's challenge check and nginx's client address are exercised by the
-- challenge-edge test, and HTTP by the full Compose fixture.
local real_ngx = ngx
local json = require("cjson.safe")
-- Load the real network and HMAC libraries before ngx is narrowed below.
require("resty.ipmatcher")
local hmac = require("resty.hmac")
local function sha256_mac(key, message, hex)
    return assert(hmac:new(key, hmac.ALGOS.SHA256)):final(message, hex)
end
local headers = {}
package.preload["apisix.core"] = function()
    return {
        json = json,
        request = {
            header = function(_, name) return headers[string.lower(name)] end,
            set_header = function(_, name, value) headers[string.lower(name)] = value end,
        },
        response = {exit = function(status, body) return status, body end},
        schema = {check = function() return true end},
    }
end
-- One browser's guest cookie: its audience and data, or nil once cleared.
local jar, saves = nil, 0
package.loaded["resty.session"] = {
    open = function(config)
        local data
        if jar and jar.audience == config.audience then
            data = {}
            for key, value in pairs(jar.data) do data[key] = value end
        end
        local current = {}
        function current.get(_, key) return data and data[key] end
        function current.set_data(_, value) data = value end
        function current.save()
            jar, saves = {audience = config.audience, data = data}, saves + 1
            return true
        end
        function current.close() end
        return current, nil, data ~= nil
    end,
}
local test_ngx = setmetatable({
    time = real_ngx.time,
    decode_base64 = real_ngx.decode_base64,
    header = {}, arg = {}, status = 200,
}, {__index = real_ngx})
_G.ngx = test_ngx
local identity = dofile("/source/src/depositarai/operations/deployment/public_entry/identity.lua")
package.loaded["depositar_identity"] = identity
local admission = dofile("/source/deploy/config/public-entry/abuse.lua")
local response = dofile("/source/src/depositarai/operations/deployment/public_entry/quota_response.lua")
-- The guest-only mode: a new identity only from a challenge the edge verified.
local anonymous = {
    bucket = string.rep("a", 64),
    quota_per_guest = 20, guest_lifetime_seconds = 86400,
    windows = {Individual = 3600, Network = 3600, Global = 600, Session = 3600},
    internal_networks = {"10.253.250.49/32", "10.253.250.0/28", "fd00:1:2::/48"},
}
-- Anubis's signed header.payload of two different passes.
local pass_a = "eyJhbGciOiJFZERTQSJ9.eyJjaGFsbGVuZ2UiOiJhIn0"
local pass_b = "eyJhbGciOiJFZERTQSJ9.eyJjaGFsbGVuZ2UiOiJiIn0"
local function guest(challenge, remote, sent)
    headers = sent or {}
    local ctx = {var = {remote_addr = remote or "203.0.113.9"},
        depositar_challenge = challenge, depositar_authorization = "Bearer fixture-search-token"}
    return identity.handler(anonymous)(nil, ctx)
end
local function denied(challenge)
    local before = saves
    ngx.header["Content-Type"] = nil
    local status, body = guest(challenge)
    assert(status == 403, tostring(status))
    assert(ngx.header["Content-Type"] == "application/json")
    assert(body.error.code == "challenge_required")
    assert(body.error.verification_path == "/verify")
    assert(saves == before and headers["x-depositar-subject"] == nil)
end
denied(nil)
for _, malformed in ipairs({"", "a", "a.b.c", "a b.c", "a.b;c", "\"a.b\"",
    string.rep("a", 4096) .. ".b", {pass_a}}) do
    denied(malformed)
end
assert(jar == nil)
assert(guest(pass_a, nil, {["x-id-token"] = "untrusted", cookie = "fixture"}) == nil)
assert(headers["authorization"] == "Bearer fixture-search-token")
assert(headers["x-id-token"] == nil and headers["cookie"] == nil)
local first = headers["x-depositar-subject"]
assert(#first == 64 and saves == 1)
-- The identity is keyed by its own derivation of the guest secret, never by
-- the secret that also encrypts the cookie.
local challenge = "depositar-guest-challenge:" .. anonymous.bucket .. ":" .. pass_a
local guest_secret = string.rep("b", 64)
assert(first == sha256_mac(sha256_mac(guest_secret, "depositar-key:guest-challenge"),
    challenge, true))
assert(first ~= sha256_mac(guest_secret, challenge, true))
assert(headers["x-depositar-principal-kind"] == "guest")
assert(headers["x-depositar-access-mode"] == "anonymous")
assert(headers["x-depositar-turn-limit"] == "20")
assert(headers["x-depositar-window-seconds"] == "3600")
assert(headers["x-depositar-quota-pool-limit"] == nil)
assert(jar.data.expires - ngx.time() == 86400)
-- The cookie carries the identity on routes without a challenge, and keeps
-- it when a later pass arrives.
assert(guest(nil) == nil and headers["x-depositar-subject"] == first)
assert(guest(pass_b) == nil and headers["x-depositar-subject"] == first)
assert(saves == 1)
-- Clearing the cookie never yields a free identity: without a pass it asks
-- for the challenge, and the same pass gives back the same identity.
jar = nil
denied(nil)
assert(guest(pass_a) == nil and headers["x-depositar-subject"] == first)
jar = nil
assert(guest(pass_b) == nil and headers["x-depositar-subject"] ~= first)
-- A guest cookie of the mixed mode, or an expired one, is not a guest here.
jar = {audience = "depositar-guest:" .. anonymous.bucket,
    data = {id = string.rep("c", 64), bucket = anonymous.bucket, expires = ngx.time() + 60}}
denied(nil)
jar = {audience = "depositar-anonymous:" .. anonymous.bucket,
    data = {id = string.rep("c", 64), bucket = anonymous.bucket, expires = ngx.time() - 1}}
denied(nil)
jar.data.expires = ngx.time() + 60
assert(guest(nil) == nil and headers["x-depositar-subject"] == string.rep("c", 64))

-- The source network is the address nginx's realip accepted; headers a
-- browser could send are never read. Expected values come from Python's
-- ipaddress, which the website uses to parse the forwarded network.
local spoofed = {["x-real-ip"] = "198.51.100.1", ["forwarded"] = "for=192.0.2.1",
    ["x-forwarded-for"] = "192.0.2.2", ["x-depositar-client-network"] = "192.0.2.0/24"}
local produced = {}
-- The quota counts each network under an HMAC with its own derived key.
local network_key = sha256_mac(guest_secret, "depositar-key:client-network")
local counted = {}
for _, case in ipairs(assert(json.decode(os.getenv("DEPOSITAR_TEST_NETWORKS")))) do
    assert(guest(nil, case[1], spoofed) == nil, case[1])
    produced[case[1]] = headers["x-depositar-client-network"]
    assert(headers["x-depositar-client-network"] == case[2],
        case[1] .. " -> " .. tostring(headers["x-depositar-client-network"]))
    local key = headers["x-depositar-network-key"]
    assert(key == sha256_mac(network_key, case[2], true), case[1])
    assert(counted[key] == nil or counted[key] == case[2], case[1])
    counted[key] = case[2]
end
-- The harness hands these to the website's parser.
print("client networks: " .. json.encode(produced))
for _, invalid in ipairs({"", "unix:", "203.0.113", "2001:db8::g", "::ffff:1.2.3"}) do
    local status, body = guest(nil, invalid)
    assert(status == 503 and body.error.code == "service_unavailable", invalid)
end
-- A request still from a trusted proxy or the entrance's own networks lost
-- its client address and is counted nowhere.
for _, internal in ipairs({"10.253.250.49", "10.253.250.5", "::ffff:10.253.250.49",
    "fd00:1:2:3::1"}) do
    headers = {}
    local status, body = guest(nil, internal)
    assert(status == 503 and body.error.code == "service_unavailable", internal)
    assert(headers["x-depositar-client-network"] == nil, internal)
end
assert(guest(nil, "10.253.250.50") == nil)
assert(headers["x-depositar-client-network"] == "10.253.250.0/24")
-- A list that does not parse refuses every request.
local listed = anonymous.internal_networks
anonymous.internal_networks = {"not-a-network"}
assert(guest(nil) == 503)
anonymous.internal_networks = listed
-- Each rule names and expires its own window.
test_ngx.time = function() return 7 * 3600 + 650 end
assert(guest(pass_a) == nil)
for rule, expected in pairs({individual = {"7", "2950"}, network = {"7", "2950"},
    global = {"43", "550"}, session = {"7", "2950"}}) do
    assert(headers["x-depositar-" .. rule .. "-period"] == expected[1], rule)
    assert(headers["x-depositar-" .. rule .. "-ttl"] == expected[2], rule)
end
assert(headers["x-depositar-pool-period"] == nil)
test_ngx.time = real_ngx.time

-- Shared counts never reach the browser; its own count and resets do.
local function check_headers(prefix, reset)
    assert(ngx.header["Retry-After"] == tostring(math.ceil(reset)))
    for _, shared in ipairs({"Global", "Network"}) do
        assert(ngx.header["X-" .. shared .. "-RateLimit-Remaining"] == nil, shared)
    end
    assert(ngx.header["X-" .. prefix .. "-RateLimit-Reset"] == reset)
end
local function filtered(prefix, kind, body, reset, chunk_size, others, conf)
    conf = conf or {translate = true}
    reset = reset or 12.2
    ngx.status, ngx.header = 429, {
        ["X-" .. prefix .. "-RateLimit-Remaining"] = 0,
        ["X-" .. prefix .. "-RateLimit-Reset"] = reset,
        ["Retry-After"] = "2", ["Content-Length"] = #body,
    }
    for name, value in pairs(others or {}) do ngx.header[name] = value end
    headers = {["x-depositar-principal-kind"] = kind}
    local ctx = {
        depositar_admission_rejection = "quota",
        depositar_quota_scope = prefix:lower(),
    }
    response.header_filter(conf, ctx)
    local output = {}
    chunk_size = chunk_size or #body
    for offset = 1, #body, chunk_size do
        ngx.arg = {body:sub(offset, offset + chunk_size - 1), offset + chunk_size > #body}
        response.body_filter(conf, ctx)
        output[#output + 1] = ngx.arg[1] or ""
    end
    check_headers(prefix, reset)
    return table.concat(output)
end
local native = '{"error":{"code":"quota_exceeded"}}'
for _, case in ipairs({
    {"Individual", "guest", "guest_quota_exceeded"},
    {"Network", "guest", "pool_quota_exceeded",
        {["X-Individual-RateLimit-Remaining"] = 5}},
    {"Global", "guest", "global_quota_exceeded",
        {["X-Individual-RateLimit-Remaining"] = 5, ["X-Network-RateLimit-Remaining"] = 9}},
}) do
    local result = assert(json.decode(filtered(case[1], case[2], native, 12.2, 7, case[4])))
    assert(result.error.code == case[3], case[1])
    assert(result.error.retry_after_seconds == 13)
end
for _, original in ipairs({
    '{"error":{"code":"busy"}}', '{"error":{"code":"session_capacity"}}',
    '{"error":{"code":"rate_limited"}}', '{"error":{"code":"quota_exceeded","extra":1}}',
    "invalid-json", string.rep("x", 5000),
}) do assert(filtered("Global", "guest", original, 10, 17) == original) end
assert(filtered("Individual", "invalid", native) == native)
assert(ngx.header["X-Individual-RateLimit-Remaining"] == 0)
-- Session creation keeps the native body.
assert(filtered("Global", "guest", native, 10, 7, nil, {translate = false}) == native)
-- A request can spend the last place and then get a website busy reply.
-- Keep its framing and delay, even if the counter now reads zero.
ngx.status, ngx.header = 429, {
    ["X-Global-RateLimit-Remaining"] = 0,
    ["X-Global-RateLimit-Reset"] = 30,
    ["Content-Length"] = 25, ["Retry-After"] = "2",
}
local busy = {}
response.header_filter({translate = true}, busy)
assert(busy.depositar_quota_response == nil)
assert(ngx.header["Content-Length"] == 25 and ngx.header["Retry-After"] == "2")
assert(ngx.header["X-Global-RateLimit-Remaining"] == nil)
-- An admitted request hides shared counts too.
ngx.status, ngx.header = 200, {["X-Global-RateLimit-Remaining"] = 41,
    ["X-Network-RateLimit-Remaining"] = 7, ["X-Individual-RateLimit-Remaining"] = 3}
response.header_filter({translate = true}, {})
assert(ngx.header["X-Global-RateLimit-Remaining"] == nil)
assert(ngx.header["X-Network-RateLimit-Remaining"] == nil)
assert(ngx.header["X-Individual-RateLimit-Remaining"] == 3)

-- The Redis command for one session can be waiting while a peer reaches the
-- same limiter. A timeout must exit without retrying or changing the quota
-- result or shared configuration seen by that peer.
local timeout_calls = 0
local limiter = {
    name = "limit-count",
    access = function(_, ctx)
        if ctx.wait_for_redis then
            timeout_calls = timeout_calls + 1
            coroutine.yield()
            return 500, {error_msg = "timeout"}
        end
        return 429
    end,
}
local config = {_meta = {error_response = assert(json.decode(native))}}
local function limit(ctx)
    ctx.plugins = {limiter, config}
    admission.access(nil, ctx)
    return ctx.plugins[1].access(ctx.plugins[2], ctx)
end

local late = {wait_for_redis = true, var = {remote_addr = "unix:"}}
local pending = coroutine.create(function() return limit(late) end)
assert(coroutine.resume(pending) and coroutine.status(pending) == "suspended")

local peer = {var = {remote_addr = "unix:"}}
assert(limit(peer) == 429 and peer.depositar_admission_rejection == "quota")
assert(ngx.shared.depositar_defense_counts:get("quota_unknown") == 1)
ngx.status, ngx.var, ngx.header = 429, {}, {
    ["X-Individual-RateLimit-Remaining"] = 0,
    ["X-Global-RateLimit-Remaining"] = 0,
    ["X-Global-RateLimit-Reset"] = 12.2,
}
admission.header_filter(nil, peer)
assert(ngx.var.depositar_audit_sample == "1")
-- The refusal named no counter, so no reset time is known to be its own.
response.header_filter({translate = false}, peer)
assert(ngx.header["Retry-After"] == "2")

for _, scope in ipairs({"Individual", "Network", "Global"}) do
    local client = {depositar_audit_peer = true, var = {remote_addr = "unix:"}}
    ngx.var, ngx.header = {}, {
        ["X-Individual-RateLimit-Remaining"] = 0,
        ["X-" .. scope .. "-RateLimit-Remaining"] = 0,
        ["X-" .. scope .. "-RateLimit-Reset"] = 12.2,
    }
    assert(limit(client) == 429)
    assert(ngx.shared.depositar_defense_counts:get("quota_" .. scope:lower()) == 1)
    admission.header_filter(nil, client)
    assert(ngx.header["X-Depositar-Admission"] == scope:lower() .. "_quota")
    response.header_filter({translate = false}, client)
    assert(ngx.header["Retry-After"] == "13")
end

for _, rate in ipairs({
    {key = "remote_addr", event = "entry_rate_address"},
    {key = "http_x_depositar_client_network", event = "entry_rate_network"},
}) do
    local rate_limiter = {name = "limit-req", access = function() return 429 end}
    local client = {plugins = {rate_limiter, {key = rate.key}}, var = {uri = "/api/turn"}}
    admission.access(nil, client)
    for _ = 1, 65 do
        assert(client.plugins[1].access(client.plugins[2], client) == 429)
    end
    assert(ngx.shared.depositar_defense_counts:get(rate.event) == 65)
end

ngx.var, ngx.header = {}, {}
local resumed, status, body = coroutine.resume(pending)
assert(resumed and status == 503 and body.error.code == "service_unavailable")
assert(timeout_calls == 1 and late.depositar_admission_rejection == nil)
assert(config._meta.error_response.error.code == "quota_exceeded")
ngx.status = status
admission.header_filter(nil, late)
assert(ngx.header["Retry-After"] == "2")
assert(ngx.header["Content-Type"] == "application/json")
print("identity and quota response Lua contracts passed")
