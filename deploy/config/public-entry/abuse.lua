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
local defense_events = {
    "quota_individual", "quota_network", "quota_global", "quota_unknown",
    "entry_rate_network", "entry_rate_address",
}

local function publish_counts(premature)
    if premature then return end
    local output = io.open("/dev/stdout", "a")
    if not output then return end
    for _, name in ipairs(defense_events) do
        output:write(string.format('{"event":"defense_count","defense":"%s","total":%d}\n',
            name, ngx.shared.depositar_defense_counts:get(name) or 0))
    end
    output:close()
end

function _M.init()
    if ngx.worker.id() == 0 then
        assert(ngx.timer.at(0, publish_counts))
        assert(ngx.timer.every(60, publish_counts))
    end
end

function _M.check_schema(conf)
    return core.schema.check(_M.schema, conf)
end

function _M.rewrite(conf, ctx)
    local id = ngx.req.get_headers(0)["x-request-id"]
    if ngx.var.realip_remote_addr ~= conf.peer or type(id) ~= "string"
        or #id ~= 32 or id:find("[^0-9a-f]") then
        id = ngx.var.request_id
    else
        ctx.depositar_audit_peer = true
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
            if status == 429 then
                ctx.depositar_admission_rejection = outcome
                if outcome == "quota" then
                    -- Evaluated counters leave headers even when a later
                    -- counter rejects. The last evaluated scope wins.
                    for _, scope in ipairs({"Global", "Network", "Individual"}) do
                        local remaining = ngx.header["X-" .. scope .. "-RateLimit-Remaining"]
                        if remaining ~= nil then
                            if tonumber(remaining) == 0 then
                                ctx.depositar_quota_scope = scope:lower()
                            end
                            break
                        end
                    end
                end
                if ctx.var.uri ~= "/healthz" then
                    local name = outcome == "quota"
                        and "quota_" .. (ctx.depositar_quota_scope or "unknown")
                        or (conf.key == "http_x_depositar_client_network"
                            and "entry_rate_network" or "entry_rate_address")
                    ngx.shared.depositar_defense_counts:incr(name, 1, 0)
                end
            end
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
    elseif status >= 500 and not ngx.var.upstream_http_x_request_id then
        return ngx.var.upstream_status == "503" and "upstream_503" or "unavailable"
    end
    return "request"
end

local function relay_signals(outcome, ctx)
    local turn = ngx.header["X-Depositar-Turn-Signal"]
    ngx.header["X-Depositar-Turn-Signal"] = nil
    ngx.header["X-Depositar-Admission"] = nil
    if not ctx.depositar_audit_peer then return end
    if outcome == "rate_limit" then
        ngx.header["X-Depositar-Admission"] = outcome
    elseif outcome == "quota" and ctx.depositar_quota_scope then
        ngx.header["X-Depositar-Admission"] = ctx.depositar_quota_scope .. "_quota"
    elseif ctx.depositar_observe_turn and ngx.status == 200
        and type(turn) == "string"
        and (turn == "unsafe" or (#turn == 32 and not turn:find("[^a-f0-9]"))) then
        ngx.header["X-Depositar-Turn-Signal"] = turn
    end
end

local function sample(outcome, address)
    local minute = tostring(math.floor(ngx.now() / 60))
    local key = outcome .. ":" .. minute .. ":" .. address
    local count = ngx.shared.depositar_audit_samples:incr(key, 1, 0, 120)
    if not count or count % 32 ~= 1 then return "0" end
    local spent = ngx.shared.depositar_audit_budget:incr(minute, 1, 0, 120)
    return spent and spent <= 120 and tostring(count) or "0"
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
    if outcome == "quota" or outcome == "rate_limit" then
        ngx.var.depositar_audit_sample = sample(outcome, ctx.var.remote_addr)
    end
    relay_signals(outcome, ctx)
    ngx.header["X-Request-ID"] = ngx.var.depositar_audit_id
end

return _M
