local core = require("apisix.core")
local hmac = require("resty.hmac")
local random = require("resty.random")
local identity = require("depositar_identity")

local _M = {
    version = 0.1,
    priority = 12000,
    name = "depositar-abuse",
    schema = {
        type = "object",
        properties = {peer = {type = "string"}},
        required = {"peer"},
        additionalProperties = false,
    },
}
local admission_events = { ["limit-req"] = "rate_limit", ["limit-count"] = "quota" }

function _M.check_schema(conf)
    return core.schema.check(_M.schema, conf)
end

function _M.rewrite(conf, ctx)
    local id = ngx.req.get_headers(0)["x-request-id"]
    if ngx.var.realip_remote_addr ~= conf.peer or type(id) ~= "string"
        or #id ~= 32 or id:find("[^0-9a-f]") then
        id = ngx.var.request_id
    end
    ngx.var.depositar_audit_id = id
    core.request.set_header(ctx, "X-Request-ID", id)
end

local function observe_admission(plugin, outcome)
    return setmetatable({
        access = function(conf, ctx)
            local status, body = plugin.access(conf, ctx)
            if status == 500 then
                -- A Redis timeout can arrive after a quota write. Fail closed
                -- without replaying it. Exit here so the limiter's configured
                -- 429 body cannot mask this as an exhausted quota.
                ngx.header["Content-Type"] = "application/json"
                return core.response.exit(503, {error = {code = "service_unavailable"}})
            end
            if status == 429 then ctx.depositar_admission_rejection = outcome end
            return status, body
        end,
    }, {__index = plugin})
end

function _M.access(_, ctx)
    local plugins = ctx.plugins
    if not plugins then return end
    -- Wrap only this request's route plugins. APISIX hashes the original
    -- plugin configuration into the persisted quota keys.
    for index = 1, #plugins, 2 do
        local plugin = plugins[index]
        local outcome = admission_events[plugin.name]
        if outcome then plugins[index] = observe_admission(plugin, outcome) end
    end
end

local function source(address)
    local network = identity.client_network(address)
    if not network then return "" end
    local keys = ngx.shared.depositar_audit_keys
    local key = keys:get("hmac")
    if not key then
        local fresh = random.bytes(32, true)
        if fresh then keys:safe_add("hmac", fresh, 86400) end
        key = keys:get("hmac")
    end
    local mac = key and hmac:new(key, hmac.ALGOS.SHA256)
    local digest = mac and mac:final(network, true)
    return digest and digest:sub(1, 32) or ""
end

local function event(ctx)
    local status = ngx.status
    if not ngx.var.upstream_status then
        if ctx.depositar_admission_rejection then return ctx.depositar_admission_rejection end
        if ctx.depositar_challenge_failed then return "challenge_failed" end
        if status >= 500 then return "unavailable" end
        if status >= 400 then return "deny" end
    elseif ngx.var.upstream_status == "503"
        and not ngx.var.upstream_http_x_request_id then
        return "upstream_503"
    end
    return "request"
end

function _M.header_filter(_, ctx)
    if (ngx.status == 429 or ngx.status == 503) and not ngx.header["Retry-After"] then
        ngx.header["Retry-After"] = "2"
    end
    local outcome = event(ctx)
    ngx.var.depositar_audit_event = outcome
    if outcome ~= "request" then
        ngx.var.depositar_audit_source = source(ctx.var.remote_addr)
    end
    ngx.header["X-Request-ID"] = ngx.var.depositar_audit_id
end

return _M
