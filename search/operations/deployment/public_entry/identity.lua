-- Trust only the preceding OIDC plugin, our dedicated encrypted guest cookie,
-- or, in the guest-only mode, the challenge the edge verified for this request.
local core = require("apisix.core")
local session = require("resty.session")
local random = require("resty.random")
local hmac = require("resty.hmac")
local ipmatcher = require("resty.ipmatcher")
local to_hex = require("resty.string").to_hex
local sha256 = require("resty.sha256")

local _M = {}
local UNAVAILABLE = {error = {code = "service_unavailable"}}
-- The edge answers the same when its own challenge check fails.
local CHALLENGE_REQUIRED = {
    error = {code = "challenge_required", verification_path = "/verify"},
}

local function hex_subject(value)
    return type(value) == "string" and #value == 64
        and not string.find(value, "[^0-9a-f]")
end

local function user_subject(encoded, options)
    if type(encoded) ~= "string" or #encoded > 32768 then return nil end
    local decoded = ngx.decode_base64(encoded)
    local claims = decoded and core.json.decode(decoded)
    if type(claims) ~= "table" or claims.iss ~= options.issuer
        or type(claims.sub) ~= "string" or #claims.sub < 1 or #claims.sub > 255
        or string.find(claims.sub, "[%z%c]") then return nil end
    local audience_ok, audience_count = false, 1
    if type(claims.aud) == "string" then
        audience_ok = claims.aud == options.client_id
    elseif type(claims.aud) == "table" then
        audience_count = #claims.aud
        if audience_count < 1 or audience_count > 16 then return nil end
        local entries = 0
        for key, value in pairs(claims.aud) do
            if type(key) ~= "number" or key ~= math.floor(key)
                or key < 1 or key > audience_count or type(value) ~= "string"
                or #value < 1 or #value > 255 then return nil end
            entries = entries + 1
            if value == options.client_id then audience_ok = true end
        end
        if entries ~= audience_count then return nil end
    end
    if not audience_ok or (claims.azp ~= nil and claims.azp ~= options.client_id)
        or (audience_count > 1 and claims.azp ~= options.client_id) then return nil end
    local digest = sha256:new()
    if not digest or not digest:update(claims.iss .. string.char(0) .. claims.sub) then
        return nil
    end
    return to_hex(digest:final())
end

local function has_login_cookie(ctx)
    if ctx.depositar_had_login_cookie ~= nil then
        return ctx.depositar_had_login_cookie
    end
    local cookie = core.request.header(ctx, "Cookie")
    return type(cookie) == "string"
        and string.find(";" .. cookie, ";%s*__Host%-depositar%-login=") ~= nil
end

local function ipv4_network(value)
    return string.format("%d.%d.%d.0/24", math.floor(value / 16777216),
        math.floor(value / 65536) % 256, math.floor(value / 256) % 256)
end

-- The client's source network: IPv4 /24 or IPv6 /48, in the compressed text
-- form of RFC 5952. A /48 is one site's usual allocation, so its 65,536 /64s
-- count as one place. IPv4-mapped and 6to4 addresses count as the IPv4
-- network they carry. The address is nginx's remote_addr, which realip takes
-- only from the trusted edge's X-Real-IP; browser headers never reach it.
local function client_network(address)
    local value = ipmatcher.parse_ipv4(address)
    if value then return ipv4_network(value) end
    local words = ipmatcher.parse_ipv6(address)
    if not words then return nil end
    if words[1] == 0 and words[2] == 0 and words[3] == 65535 then
        return ipv4_network(words[4])
    end
    if math.floor(words[1] / 65536) == 0x2002 then
        return ipv4_network(words[1] % 65536 * 65536
            + math.floor(words[2] / 65536))
    end
    local groups = {math.floor(words[1] / 65536), words[1] % 65536,
        math.floor(words[2] / 65536)}
    -- At least five zero groups end the prefix, more than any zero run in
    -- front of them, so only that tail is written as "::".
    local last = 0
    for index, group in ipairs(groups) do
        if group ~= 0 then last = index end
    end
    local parts = {}
    for index = 1, last do parts[index] = string.format("%x", groups[index]) end
    return table.concat(parts, ":") .. "::/48"
end

-- Anubis signs "header.payload", and the payload names one solved challenge.
-- Neither part changes while the signature still verifies, so one pass
-- yields one identity however its cookie is re-sent.
-- Whether the address is in one of the matcher's networks, reading an
-- IPv4-mapped IPv6 address as its IPv4 address.
local function internal_address(matcher, address)
    if matcher:match(address) then return true end
    local words = ipmatcher.parse_ipv6(address)
    if not words or words[1] ~= 0 or words[2] ~= 0 or words[3] ~= 65535 then
        return false
    end
    local value = words[4]
    return matcher:match(string.format("%d.%d.%d.%d", math.floor(value / 16777216),
        math.floor(value / 65536) % 256, math.floor(value / 256) % 256, value % 256))
        and true or false
end

-- A key for one purpose, derived from the guest secret under a fixed label,
-- so the cookie's secret is never also the key of another construction.
local function derived_key(secret, label)
    local mac = hmac:new(secret, hmac.ALGOS.SHA256)
    return mac and mac:final("depositar-key:" .. label)
end

local function challenge_subject(secret, options, signed)
    if type(signed) ~= "string" or #signed > 4096
        or not string.find(signed, "^[%w_-]+%.[%w_-]+$") then
        return nil
    end
    local key = derived_key(secret, "guest-challenge")
    local mac = key and hmac:new(key, hmac.ALGOS.SHA256)
    return mac and mac:final("depositar-guest-challenge:" .. options.bucket
        .. ":" .. signed, true)
end

-- The opaque name the quota counts a source network under, so the
-- persistent counter store never holds a visitor's address range.
local function network_key(network)
    local secret = os.getenv("DEPOSITAR_GUEST_SESSION_SECRET")
    if not hex_subject(secret) then return nil end
    local key = derived_key(secret, "client-network")
    local mac = key and hmac:new(key, hmac.ALGOS.SHA256)
    return mac and mac:final(network, true)
end

local function new_guest(secret, options, challenge)
    if options.access_mode == "anonymous" then
        return challenge_subject(secret, options, challenge)
    end
    local bytes = random.bytes(32, true)
    return bytes and to_hex(bytes)
end

-- Return the guest subject, or nil and "challenge_required" when a guest-only
-- entrance has neither a guest cookie nor a passed challenge.
local function guest_subject(options, challenge)
    local secret = os.getenv("DEPOSITAR_GUEST_SESSION_SECRET")
    if not hex_subject(secret) then return nil end
    local lifetime = options.guest_lifetime_seconds
    -- open(), not start(), avoids extending the absolute guest identity lifetime.
    local ok, current, _, exists = pcall(session.open, {
        secret = secret,
        -- A guest cookie from one mode is never a guest of the other.
        audience = (options.access_mode == "anonymous" and "depositar-anonymous:"
            or "depositar-guest:") .. options.bucket,
        cookie_name = "__Host-depositar-guest",
        cookie_path = "/",
        cookie_secure = true,
        cookie_http_only = true,
        cookie_same_site = "Lax",
        absolute_timeout = lifetime,
        idling_timeout = 0,
        rolling_timeout = 0,
        remember = false,
    })
    if not ok or not current then return nil end
    local subject = exists and current:get("id")
    local expires = exists and current:get("expires")
    if exists and hex_subject(subject) and current:get("bucket") == options.bucket
        and type(expires) == "number" and expires > ngx.time()
        and expires <= ngx.time() + lifetime then
        current:close()
        return subject
    end
    subject = new_guest(secret, options, challenge)
    if not subject then
        current:close()
        if options.access_mode == "anonymous" then return nil, "challenge_required" end
        return nil
    end
    current:set_data({id = subject, bucket = options.bucket,
        expires = ngx.time() + lifetime})
    local saved, result = pcall(current.save, current)
    current:close()
    if not saved or not result then return nil end
    return subject
end

local function set_header(ctx, name, value)
    core.request.set_header(ctx, name, tostring(value))
    local variable = "http_" .. string.lower(name):gsub("-", "_")
    ctx.var[variable] = nil
end

local function reject(code)
    return 401, {error = {code = code or "authentication_required"}}
end

local function principal(options, ctx)
    if options.access_mode == "anonymous" then
        local subject, failure = guest_subject(options, ctx.depositar_challenge)
        if failure then
            -- APISIX serializes the table without setting its content type.
            ngx.header["Content-Type"] = "application/json"
            return nil, nil, 403, CHALLENGE_REQUIRED
        end
        if not subject then return nil, nil, 503, UNAVAILABLE end
        return subject, "guest"
    end
    local encoded = core.request.header(ctx, "X-ID-Token")
    if encoded ~= nil then
        local subject = user_subject(encoded, options)
        if not subject then return nil, nil, reject() end
        return subject, "user"
    elseif options.access_mode ~= "mixed" or options.redirect or has_login_cookie(ctx) then
        -- Expired/invalid login must not silently become a new guest session.
        return nil, nil, reject()
    end
    local subject = guest_subject(options)
    if not subject then return nil, nil, 503, UNAVAILABLE end
    return subject, "guest"
end

function _M.handler(options)
    -- A list that fails to parse leaves no matcher, and every request fails.
    local internal = options.internal_networks
        and ipmatcher.new(options.internal_networks)
    return function(_, ctx)
        local edge_key = os.getenv("DEPOSITAR_EDGE_KEY")
        if not hex_subject(edge_key) then return 503, UNAVAILABLE end
        local address = ctx.var.remote_addr
        if options.internal_networks
            and (not internal or internal_address(internal, address)) then
            return 503, UNAVAILABLE
        end
        local network = client_network(address)
        if not network then return 503, UNAVAILABLE end
        local counted = options.access_mode == "anonymous" and network_key(network)
        if counted == nil then return 503, UNAVAILABLE end
        local subject, kind, status, body = principal(options, ctx)
        if not subject then return status, body end
        for _, name in ipairs({"X-ID-Token", "X-Raw-ID-Token", "X-Userinfo",
            "X-Access-Token", "X-Refresh-Token", "Cookie"}) do
            core.request.set_header(ctx, name, nil)
        end
        core.request.set_header(ctx, "Authorization", ctx.depositar_authorization)
        set_header(ctx, "X-Depositar-Subject", subject)
        set_header(ctx, "X-Depositar-Edge-Key", edge_key)
        set_header(ctx, "X-Depositar-Principal-Kind", kind)
        set_header(ctx, "X-Depositar-Access-Mode", options.access_mode)
        set_header(ctx, "X-Depositar-Turn-Limit",
            kind == "guest" and options.quota_per_guest or options.quota_per_account)
        set_header(ctx, "X-Depositar-Window-Seconds", options.windows.Individual)
        set_header(ctx, "X-Depositar-Quota-Bucket", options.bucket)
        set_header(ctx, "X-Depositar-Client-Network", network)
        if counted then set_header(ctx, "X-Depositar-Network-Key", counted) end
        if options.quota_guest_pool then
            set_header(ctx, "X-Depositar-Quota-Pool-Limit",
                kind == "guest" and options.quota_guest_pool or options.quota_user_pool)
        end
        -- Every rule counts in its own epoch-aligned window and expires at
        -- that window's next boundary.
        local now = ngx.time()
        for name, seconds in pairs(options.windows) do
            set_header(ctx, "X-Depositar-" .. name .. "-Period", math.floor(now / seconds))
            set_header(ctx, "X-Depositar-" .. name .. "-TTL", seconds - (now % seconds))
        end
        if options.redirect then ngx.header["Location"] = "/"; return 302 end
    end
end

return _M
