-- A shared refusal releases the rules it passed. Once admitted, only the
-- website's proof of this request's nonce can release the whole reservation.
local core = require("apisix.core")
local hmac = require("resty.hmac")
local random = require("resty.random")
local redis = require("resty.redis")
local to_hex = require("resty.string").to_hex

local NONCE = "X-Depositar-Quota-Nonce"
local PROOF = "X-Depositar-Quota-Refund"
local PROOF_LABEL = "depositar-quota-refund:"
-- The gateway's Redis ACL allows only this namespace on the counted routes.
local NAMESPACE = "plugin-limit-count:v1:"
local BEFORE_REFUSAL = {network = 1, global = 2}
-- Atomic: release one count per key while its window lasts. A key that has
-- expired is never recreated, and no counter goes below zero.
local RELEASE = [[
local released = 0
for _, key in ipairs(KEYS) do
  if redis.call('pttl', key) > 0 then
    if redis.call('incrby', key, -1) < 0 then
      redis.call('incrby', key, 1)
    else
      released = released + 1
    end
  end
end
return released
]]

local _M = {
    version = 0.1,
    -- Only a request that passed both limiters receives a nonce.
    priority = -1000,
    name = "depositar-quota-refund",
    schema = {
        type = "object",
        properties = {
            counters = {
                type = "array", minItems = 1, maxItems = 8,
                items = {type = "string", minLength = 1, maxLength = 512},
            },
            redis_host = {type = "string", minLength = 1, maxLength = 253},
            redis_port = {type = "integer", minimum = 1, maximum = 65535},
            redis_username = {type = "string", minLength = 1, maxLength = 64},
            redis_timeout = {type = "integer", minimum = 1, maximum = 10000},
        },
        required = {"counters", "redis_host", "redis_port", "redis_username",
            "redis_timeout"},
        additionalProperties = false,
    },
}

function _M.check_schema(conf)
    return core.schema.check(_M.schema, conf)
end

-- This request's counter names, or nil when one does not resolve.
local function counter_names(conf, ctx)
    local names = {}
    for index, template in ipairs(conf.counters) do
        local name, err, resolved = core.utils.resolve_var(template, ctx.var)
        if err or type(name) ~= "string" or not resolved or resolved < 1 then
            return nil
        end
        names[index] = name
    end
    return names
end

local function record(event)
    ngx.shared.depositar_defense_counts:incr(event, 1, 0)
end

-- All rules share the route and configuration prefix. A late release still
-- names the request's original window for each rule.
local function key_prefix(last, suffix)
    if last:sub(-#suffix) ~= suffix then return nil end
    return last:sub(1, -#suffix - 1):match("^/routes/[%w_-]+:%d+:$")
end

local function reserved_keys(conf, ctx, passed)
    local info = core.json.decode(ctx.var.rate_limiting_info or "")
    local last = type(info) == "table" and info.rate_limiting_key
    if type(last) ~= "string" then return nil end
    local keys = counter_names(conf, ctx)
    if not keys then return nil end
    passed = passed or #keys
    -- On refusal the record can stop at the last successful rule.
    local prefix = key_prefix(last, keys[passed])
    if not prefix and keys[passed + 1] then
        prefix = key_prefix(last, keys[passed + 1])
    end
    if not prefix then return nil end
    local release = {}
    for index = 1, passed do
        release[index] = NAMESPACE .. prefix .. keys[index]
    end
    return release
end

local function reservation(conf, ctx, passed)
    local keys = reserved_keys(conf, ctx, passed)
    if not keys then record("refund_key_mismatch") end
    return keys
end

local function proof(nonce)
    local secret = os.getenv("DEPOSITAR_EDGE_KEY")
    if type(secret) ~= "string" or #secret ~= 64 then return nil end
    local mac = hmac:new(secret, hmac.ALGOS.SHA256)
    return mac and mac:final(PROOF_LABEL .. nonce, true)
end

function _M.access(conf, ctx)
    -- Only this plugin names the nonce; a browser's copy never goes upstream.
    core.request.set_header(ctx, NONCE, nil)
    local keys = reservation(conf, ctx)
    local bytes = keys and random.bytes(16, true)
    if not bytes then return end
    local nonce = to_hex(bytes)
    core.request.set_header(ctx, NONCE, nonce)
    ctx.depositar_quota_refund = {nonce = nonce, keys = keys}
end

function _M.header_filter(conf, ctx)
    local value = ngx.header[PROOF]
    -- The proof answers this gateway only; the browser never sees it.
    ngx.header[PROOF] = nil
    if ngx.status ~= 429 then return end
    local state = ctx.depositar_quota_refund
    if state and type(value) == "string"
        and value == proof(state.nonce) then
        ctx.depositar_quota_release = state.keys
    elseif not state and ctx.depositar_admission_rejection == "quota" then
        -- The admission wrapper observed the native refusal before access
        -- stopped. A website reply cannot supply this request-local scope.
        local passed = BEFORE_REFUSAL[ctx.depositar_quota_scope]
        if passed then
            ctx.depositar_quota_release = reservation(conf, ctx, passed)
        end
    end
end

local function release(premature, conf, keys)
    if premature then return record("refund_unconfirmed") end
    local client = redis:new()
    client:set_timeouts(conf.redis_timeout, conf.redis_timeout,
        conf.redis_timeout)
    local ok = client:connect(conf.redis_host, conf.redis_port,
        {pool = "depositar-quota-refund"})
    if not ok then
        record("refund_unconfirmed")
        return
    end
    if (client:get_reused_times() or 0) == 0 then
        ok = client:auth(conf.redis_username,
            os.getenv("DEPOSITAR_REDIS_PASSWORD") or "")
    end
    if ok then ok = client:eval(RELEASE, #keys, unpack(keys)) end
    if not ok then
        -- A lost reply can follow a committed release. Never replay it.
        record("refund_unconfirmed")
        client:close()
        return
    end
    client:set_keepalive(10000, 8)
end

function _M.log(conf, ctx)
    local keys = ctx.depositar_quota_release
    -- Cosockets are unavailable while logging; a timer runs right after.
    if keys then
        ctx.depositar_quota_release = nil
        local ok = ngx.timer.at(0, release, conf, keys)
        if not ok then record("refund_unconfirmed") end
    end
end

return _M
