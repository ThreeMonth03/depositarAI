-- Release a request's native quota reservation when the website proves it had
-- no effect: a turn the API never admitted, or a session it had no room for.
--
-- limit-count counts every rule in Redis before forwarding, so concurrent
-- requests cannot overshoot. This plugin only undoes those same counts, once,
-- for a 429 whose proof is the edge-key HMAC of a nonce made for this request.
-- Any other outcome, a missing proof or a Redis failure keeps the count.
local core = require("apisix.core")
local hmac = require("resty.hmac")
local random = require("resty.random")
local redis = require("resty.redis")
local to_hex = require("resty.string").to_hex

local NONCE = "X-Depositar-Quota-Nonce"
local PROOF = "X-Depositar-Quota-Refund"
local PROOF_LABEL = "depositar-quota-refund:"
-- APISIX 3.19 limit-count keeps fixed-window counters under this namespace;
-- the gateway's Redis ACL in profile.py allows only the same prefix.
local NAMESPACE = "plugin-limit-count:v1:"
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
    -- Below limit-count (1002) and limit-req (1001): only counted requests arm.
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

-- Rebuild the keys limit-count just counted. It records only its last rule's
-- key, which must end with the last counter here; the route and configuration
-- prefix in front of it is shared by every rule of the same plugin instance.
-- Every counter ends with this request's number of its own epoch window, so
-- a release that runs after a window rolled over names only that window's
-- old key: an expired one is skipped, and the next window's is never named.
local function reserved_keys(conf, ctx)
    local info = core.json.decode(ctx.var.rate_limiting_info or "")
    local last = type(info) == "table" and info.rate_limiting_key
    if type(last) ~= "string" then return nil end
    local keys = counter_names(conf, ctx)
    if not keys then return nil end
    local suffix = keys[#keys]
    local prefix = string.sub(last, 1, #last - #suffix)
    if #last <= #suffix or string.sub(last, -#suffix) ~= suffix
        or not string.find(prefix, "^/routes/[%w_-]+:%d+:$") then
        return nil
    end
    for index, key in ipairs(keys) do
        keys[index] = NAMESPACE .. prefix .. key
    end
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
    local keys = reserved_keys(conf, ctx)
    local bytes = keys and random.bytes(16, true)
    if not bytes then return end
    local nonce = to_hex(bytes)
    core.request.set_header(ctx, NONCE, nonce)
    ctx.depositar_quota_refund = {nonce = nonce, keys = keys}
end

function _M.header_filter(_, ctx)
    local value = ngx.header[PROOF]
    -- The proof answers this gateway only; the browser never sees it.
    ngx.header[PROOF] = nil
    local state = ctx.depositar_quota_refund
    if state and ngx.status == 429 and type(value) == "string"
        and value == proof(state.nonce) then
        state.proven = true
    end
end

local function release(premature, conf, keys)
    if premature then return end
    local client = redis:new()
    client:set_timeouts(conf.redis_timeout, conf.redis_timeout,
        conf.redis_timeout)
    local ok, err = client:connect(conf.redis_host, conf.redis_port,
        {pool = "depositar-quota-refund"})
    if not ok then
        core.log.error("quota refund skipped: ", err)
        return
    end
    if (client:get_reused_times() or 0) == 0 then
        ok, err = client:auth(conf.redis_username,
            os.getenv("DEPOSITAR_REDIS_PASSWORD") or "")
    end
    if ok then ok, err = client:eval(RELEASE, #keys, unpack(keys)) end
    if not ok then
        core.log.error("quota refund skipped: ", err)
        client:close()
        return
    end
    client:set_keepalive(10000, 8)
end

function _M.log(conf, ctx)
    local state = ctx.depositar_quota_refund
    -- Cosockets are unavailable while logging; a timer runs right after.
    if state and state.proven then
        local ok, err = ngx.timer.at(0, release, conf, state.keys)
        if not ok then core.log.error("quota refund skipped: ", err) end
    end
end

return _M
