-- Translate native quota failures and keep shared counts private. No counters
-- or admission decisions live here.
local core = require("apisix.core")
local _M = {
    version = 0.1,
    priority = -1001,
    name = "depositar-quota-response",
    schema = {
        type = "object",
        properties = {translate = {type = "boolean", default = true}},
        additionalProperties = false,
    },
}
local MAX_BODY = 4096
-- Counts every visitor shares; a browser sees only its own remaining count.
-- Reset times stay: they follow from the window alone and the screen reads
-- them as a retry hint.
local SHARED = {"Global", "Network"}

function _M.check_schema(conf)
    return core.schema.check(_M.schema, conf)
end

local function rejected_counter()
    for _, prefix in ipairs({"Global", "Network", "Individual"}) do
        local remaining = ngx.header["X-" .. prefix .. "-RateLimit-Remaining"]
        if remaining ~= nil then
            -- Later rules have no headers when an earlier counter rejects.
            if tonumber(remaining) ~= 0 then return end
            return prefix, tonumber(ngx.header["X-" .. prefix .. "-RateLimit-Reset"])
        end
    end
end

local function retry_seconds(reset)
    if reset and reset >= 0 and reset <= 604800 then
        return math.max(1, math.ceil(reset))
    end
end

function _M.header_filter(conf, ctx)
    if ngx.status == 429 then
        local prefix, reset = rejected_counter()
        local retry = retry_seconds(reset)
        if retry and ctx.depositar_admission_rejection == "quota" then
            ngx.header["Retry-After"] = tostring(retry)
        end
        if prefix and conf.translate ~= false then
            ctx.depositar_quota_response = {
                prefix = prefix,
                kind = core.request.header(ctx, "X-Depositar-Principal-Kind"),
                retry = retry,
                chunks = {}, size = 0,
            }
            -- Body length may change only after we verify the native JSON below.
            ngx.header["Content-Length"] = nil
        end
    end
    for _, prefix in ipairs(SHARED) do
        ngx.header["X-" .. prefix .. "-RateLimit-Remaining"] = nil
    end
end

local function only_field(value, field)
    if type(value) ~= "table" then return false end
    local count = 0
    for key in pairs(value) do
        if key ~= field then return false end
        count = count + 1
    end
    return count == 1
end

function _M.body_filter(_, ctx)
    local state = ctx.depositar_quota_response
    if not state then return end
    local chunk = ngx.arg[1] or ""
    state.size = state.size + #chunk
    if state.size > MAX_BODY then
        ngx.arg[1] = table.concat(state.chunks) .. chunk
        ctx.depositar_quota_response = nil
        return
    end
    state.chunks[#state.chunks + 1] = chunk
    ngx.arg[1] = nil
    if not ngx.arg[2] then return end
    local original = table.concat(state.chunks)
    local value = core.json.decode(original)
    if (state.prefix ~= "Individual" or state.kind == "guest")
        and only_field(value, "error") and only_field(value.error, "code")
        and value.error.code == "quota_exceeded" then
        local code
        if state.prefix == "Global" then code = "global_quota_exceeded"
        -- A source network shares its allowance like a pool does.
        elseif state.prefix == "Network" then
            code = "pool_quota_exceeded"
        else code = "guest_quota_exceeded" end
        value.error.code = code
        value.error.retry_after_seconds = state.retry
        ngx.arg[1] = core.json.encode(value)
    else ngx.arg[1] = original end
    ctx.depositar_quota_response = nil
end

return _M
