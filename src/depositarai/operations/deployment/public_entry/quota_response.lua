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
-- Reset times stay for older pages. Only a refusal sets the wait from them.
local SHARED = {"Global", "Network"}

function _M.check_schema(conf)
    return core.schema.check(_M.schema, conf)
end

local function retry_seconds(reset)
    if reset and reset >= 0 and reset <= 604800 then
        return math.max(1, math.ceil(reset))
    end
end

function _M.header_filter(conf, ctx)
    local scope = ctx.depositar_quota_scope
    if ngx.status == 429 and ctx.depositar_admission_rejection == "quota"
        and scope then
        local prefix = scope:gsub("^%l", string.upper)
        local reset = ngx.header["X-" .. prefix .. "-RateLimit-Reset"]
        local retry = retry_seconds(tonumber(reset))
        if retry then
            ngx.header["Retry-After"] = tostring(retry)
        end
        if conf.translate ~= false then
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

local QUOTA_CODES = {
    Global = "global_quota_exceeded",
    -- Remove after 2027-03-31: open pages still read pool_quota_exceeded.
    Network = "pool_quota_exceeded",
    Individual = "guest_quota_exceeded",
}

-- The native quota error with this entrance's code. Any other body stays.
local function translated(state, original)
    local value = core.json.decode(original)
    if (state.prefix == "Individual" and state.kind ~= "guest")
        or not only_field(value, "error") or not only_field(value.error, "code")
        or value.error.code ~= "quota_exceeded" then
        return original
    end
    value.error.code = QUOTA_CODES[state.prefix]
    value.error.retry_after_seconds = state.retry
    return core.json.encode(value)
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
    ngx.arg[1] = translated(state, table.concat(state.chunks))
    ctx.depositar_quota_response = nil
end

return _M
