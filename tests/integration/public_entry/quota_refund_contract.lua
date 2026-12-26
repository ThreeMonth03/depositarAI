-- Execute the real refund plugin with the pinned OpenResty HMAC and variable
-- resolver. Redis and the timer are recorded here; the Redis script itself and
-- the whole gateway are exercised by the Python runtime tests.
local real_ngx = ngx
local json = require("cjson.safe")
local utils = require("apisix.core.utils")
local real_random = require("resty.random")

local headers = {}
package.loaded["apisix.core"] = {
    json = json,
    utils = utils,
    log = {error = function() end},
    request = {
        set_header = function(_, name, value) headers[string.lower(name)] = value end,
    },
    schema = {check = function() return true end},
}
local fixed_bytes
package.loaded["resty.random"] = {
    bytes = function(length, strong)
        assert(length == 16 and strong == true)
        local value = fixed_bytes
        fixed_bytes = nil
        return value or real_random.bytes(length, strong)
    end,
}
local redis_calls, redis_failures, reused = {}, {}, 0
package.loaded["resty.redis"] = {
    new = function()
        local client = {get_reused_times = function() return reused end}
        for _, name in ipairs({"set_timeouts", "connect", "auth", "eval", "close",
            "set_keepalive"}) do
            client[name] = function(_, ...)
                redis_calls[#redis_calls + 1] = {name, ...}
                if name == "eval" and redis_failures.lost_reply then
                    redis_failures.committed = redis_failures.committed + 1
                    return nil, "timeout"
                end
                if redis_failures[name] then return nil, "fixture " .. name end
                return "OK"
            end
        end
        return client
    end,
}
local timers, counts = {}, {}
_G.ngx = setmetatable({
    header = {}, status = 200,
    shared = {depositar_defense_counts = {
        incr = function(_, name, amount, initial)
            counts[name] = (counts[name] or initial) + amount
        end,
    }},
    timer = {at = function(delay, callback, ...)
        timers[#timers + 1] = {delay = delay, callback = callback, args = {...}}
        return true
    end},
}, {__index = real_ngx})

local plugin = dofile("/source/src/depositarai/operations/deployment/public_entry/quota_refund.lua")
assert(plugin.name == "depositar-quota-refund" and plugin.priority < 1001)
-- The counters come from the Python renderer, the proof from the website code.
local conf = assert(json.decode(os.getenv("DEPOSITAR_TEST_REFUND_CONF")))
local nonce = assert(os.getenv("DEPOSITAR_TEST_REFUND_NONCE"))
local proof = assert(os.getenv("DEPOSITAR_TEST_REFUND_PROOF"))
local nonce_bytes = string.gsub(nonce, "..", function(pair)
    return string.char(tonumber(pair, 16))
end)
local subject, bucket = string.rep("a", 64), string.rep("b", 64)
local prefix = "/routes/turn:2193716452:"
local global = "global:" .. bucket .. ":20000"

local function native(key)
    -- limit-count's record of the last key it counted for this request.
    return string.format('{"rate_limiting_key":"%s","rate_limiting_limit":100,'
        .. '"rate_limiting_remaining":3,"rate_limiting_reset":60}', key)
end
local function request_var(period, network)
    network = network or string.rep("c", 64)
    return {
        http_x_depositar_principal_kind = "guest",
        http_x_depositar_subject = subject,
        http_x_depositar_quota_bucket = bucket,
        http_x_depositar_network_key = network,
        http_x_depositar_individual_period = period,
        http_x_depositar_network_period = period,
        http_x_depositar_global_period = period,
    }
end
local function admit(info, bytes, drop, period)
    local ctx = {var = request_var(period or "20000")}
    ctx.var.rate_limiting_info = info
    for _, name in ipairs(drop or {}) do ctx.var[name] = nil end
    headers = {["x-depositar-quota-nonce"] = string.rep("f", 32)}
    fixed_bytes = bytes
    assert(plugin.access(conf, ctx) == nil)
    return ctx
end
local function respond(ctx, status, value, settings)
    ngx.status, ngx.header = status, {["X-Depositar-Quota-Refund"] = value}
    plugin.header_filter(settings or conf, ctx)
    assert(ngx.header["X-Depositar-Quota-Refund"] == nil)
    timers = {}
    plugin.log(settings or conf, ctx)
    local scheduled = #timers
    plugin.log(settings or conf, ctx)
    assert(#timers == scheduled)
    return #timers
end

-- Rebuild exactly the counters limit-count reserved from its last key.
local first_request = admit(native(prefix .. global))
local state = assert(first_request.depositar_quota_refund)
assert(#state.nonce == 32 and not string.find(state.nonce, "[^0-9a-f]"))
assert(headers["x-depositar-quota-nonce"] == state.nonce)
local namespace = "plugin-limit-count:v1:" .. prefix
local expected = {
    namespace .. "individual:guest:" .. subject .. ":" .. bucket .. ":20000",
    namespace .. "network:" .. string.rep("c", 64) .. ":" .. bucket .. ":20000",
    namespace .. global,
}
assert(#conf.counters == #expected and #state.keys == #expected)
for index, key in ipairs(expected) do assert(state.keys[index] == key) end
-- The next window counts under its own keys, which a late release of this
-- reservation never names.
local later = admit(native(prefix .. "global:" .. bucket .. ":20001"), nil, nil,
    "20001").depositar_quota_refund
for index, key in ipairs(expected) do
    assert(later.keys[index] == string.gsub(key, ":20000$", ":20001"))
    assert(later.keys[index] ~= key)
end
-- Each admitted request gets its own nonce.
assert(admit(native(prefix .. global)).depositar_quota_refund.nonce ~= state.nonce)

-- A missing, foreign or malformed native key never arms a refund, and the
-- browser's own nonce never travels upstream.
for _, case in ipairs({
    {}, {"not json"},
    {native(prefix .. "global:" .. bucket .. ":20001")},
    {native("/routes/turn:abc:" .. global)},
    {native("evil:" .. global)},
    {native(global)},
    {native(prefix .. "global::"), {"http_x_depositar_quota_bucket",
        "http_x_depositar_global_period"}},
}) do
    local unarmed = admit(case[1], nil, case[2])
    assert(unarmed.depositar_quota_refund == nil)
    assert(headers["x-depositar-quota-nonce"] == nil)
    assert(respond(unarmed, 429, proof) == 0)
end

-- A new rule number in the native prefix invalidates the reconstruction.
local mismatches = counts.refund_key_mismatch or 0
local changed = admit(native(prefix .. "3:" .. global))
assert(changed.depositar_quota_refund == nil)
assert(respond(changed, 429, proof) == 0)
assert(counts.refund_key_mismatch == mismatches + 1)

-- Only a 429 with the website's proof of this request's nonce is released.
local proven = admit(native(prefix .. global), nonce_bytes)
assert(proven.depositar_quota_refund.nonce == nonce)
assert(respond(proven, 200, proof) == 0)
assert(respond(admit(native(prefix .. global), nonce_bytes), 429, nil) == 0)
for _, forged in ipairs({"", string.upper(proof), string.rep("0", 64),
    {proof, proof}}) do
    assert(respond(admit(native(prefix .. global), nonce_bytes), 429, forged) == 0)
end
-- A proof copied from an earlier busy reply fits no later request.
assert(respond(admit(native(prefix .. global)), 429, proof) == 0)
proven = admit(native(prefix .. global), nonce_bytes)
assert(respond(proven, 429, proof) == 1)
local timer = timers[1]
assert(timer.delay == 0 and timer.args[1] == conf)
for index, key in ipairs(expected) do assert(timer.args[2][index] == key) end

-- The release uses the gateway's restricted user and one atomic script.
local function release(premature)
    redis_calls = {}
    timer.callback(premature, unpack(timer.args))
    local names = {}
    for index, call in ipairs(redis_calls) do names[index] = call[1] end
    return table.concat(names, ","), redis_calls
end
assert(release(true) == "")
local names, calls = release(false)
assert(names == "set_timeouts,connect,auth,eval,set_keepalive", names)
assert(calls[2][2] == "quota-redis" and calls[2][3] == 6379)
assert(calls[2][4].pool == "depositar-quota-refund")
assert(calls[3][2] == "gateway")
assert(calls[3][3] == os.getenv("DEPOSITAR_REDIS_PASSWORD"))
assert(string.find(calls[4][2], "pttl", 1, true) and calls[4][3] == #expected)
for index, key in ipairs(expected) do assert(calls[4][index + 3] == key) end
reused = 1
assert(release(false) == "set_timeouts,connect,eval,set_keepalive")
reused = 0

-- A denial ends access before the refund plugin can issue a nonce.
local function denied(scope, key, outcome)
    local ctx = {
        var = request_var("20000"),
        depositar_admission_rejection = outcome or "quota",
        depositar_quota_scope = scope,
    }
    ctx.var.rate_limiting_info = native(key)
    return respond(ctx, 429, nil)
end

local individual = expected[1]:sub(#namespace - #prefix + 1)
local network_key = expected[2]:sub(#namespace - #prefix + 1)
for _, case in ipairs({
    {"network", individual, 1}, {"network", network_key, 1},
    {"global", network_key, 2}, {"global", prefix .. global, 2},
}) do
    assert(denied(case[1], case[2]) == 1, case[1])
    timer = timers[1]
    names, calls = release(false)
    assert(names == "set_timeouts,connect,auth,eval,set_keepalive", names)
    assert(calls[4][3] == case[3])
    for index = 1, case[3] do
        assert(calls[4][index + 3] == expected[index])
    end
end
assert(denied("individual", individual) == 0)
assert(denied(nil, network_key) == 0)
assert(denied("network", network_key, "rate_limit") == 0)
assert(denied("global", individual) == 0)
assert(denied("network", prefix .. "1:" .. individual:sub(#prefix + 1)) == 0)

-- Redis may already have committed the release when its reply is lost.
redis_failures = {lost_reply = true, committed = 0}
local unconfirmed = counts.refund_unconfirmed or 0
assert(release(false) == "set_timeouts,connect,auth,eval,close")
assert(redis_failures.committed == 1)
assert(counts.refund_unconfirmed == unconfirmed + 1)
redis_failures = {}

-- Each request releases its own network's key and each rule's own window.
-- The adapter names a network by an HMAC, so no address reaches Redis.
for _, network in ipairs({string.rep("c", 64), string.rep("e", 64)}) do
    -- Here the global rule counts in 10-minute windows, the others hourly.
    local short_global_key = "global:" .. bucket .. ":120003"
    local ctx = {var = request_var("20000", network)}
    ctx.var.http_x_depositar_global_period = "120003"
    ctx.var.rate_limiting_info = native(prefix .. short_global_key)
    headers, fixed_bytes = {}, nonce_bytes
    assert(plugin.access(conf, ctx) == nil)
    local keys = assert(ctx.depositar_quota_refund).keys
    assert(headers["x-depositar-quota-nonce"] == nonce)
    local reserved = {
        namespace .. "individual:guest:" .. subject .. ":" .. bucket .. ":20000",
        namespace .. "network:" .. network .. ":" .. bucket .. ":20000",
        namespace .. short_global_key,
    }
    assert(#conf.counters == #reserved and #keys == #reserved)
    for index, key in ipairs(reserved) do assert(keys[index] == key, keys[index]) end
    assert(respond(ctx, 429, proof, conf) == 1)
    timer = timers[1]
    names, calls = release(false)
    assert(names == "set_timeouts,connect,auth,eval,set_keepalive", names)
    assert(calls[4][3] == #reserved)
    for index, key in ipairs(reserved) do assert(calls[4][index + 3] == key) end
end

-- A session the website had no room for releases the counts of its own
-- route: guest, source network and site, in the session window.
local sessions = assert(json.decode(os.getenv("DEPOSITAR_TEST_SESSION_REFUND_CONF")))
do
    local route = "/routes/session-create:2193716452:"
    local network = string.rep("c", 64)
    local session_global_key = "global:" .. bucket .. ":480"
    local ctx = {var = request_var("20000", network)}
    ctx.var.http_x_depositar_session_period = "480"
    ctx.var.rate_limiting_info = native(route .. session_global_key)
    headers, fixed_bytes = {}, nonce_bytes
    assert(plugin.access(sessions, ctx) == nil)
    local keys = assert(ctx.depositar_quota_refund).keys
    assert(headers["x-depositar-quota-nonce"] == nonce)
    local base = "plugin-limit-count:v1:" .. route
    local reserved = {
        base .. "individual:guest:" .. subject .. ":" .. bucket .. ":480",
        base .. "network:" .. network .. ":" .. bucket .. ":480",
        base .. session_global_key,
    }
    assert(#sessions.counters == #reserved and #keys == #reserved)
    for index, key in ipairs(reserved) do assert(keys[index] == key, keys[index]) end
    assert(respond(ctx, 429, proof, sessions) == 1)
end

for failure, sequence in pairs({
    connect = "set_timeouts,connect",
    auth = "set_timeouts,connect,auth,close",
    eval = "set_timeouts,connect,auth,eval,close",
}) do
    redis_failures = {[failure] = true}
    assert(release(false) == sequence, failure)
end
print("quota refund Lua contract passed")
