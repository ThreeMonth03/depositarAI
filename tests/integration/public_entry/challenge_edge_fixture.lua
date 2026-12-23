-- Stand-ins around the real challenge edge, run inside one OpenResty.
-- check() plays Anubis's verdict; gateway() plays APISIX in front of the
-- website and runs a route's real boundary function and identity adapter
-- with the real encrypted guest cookie.
local json = require("cjson.safe")

local _M = {}
local ANUBIS_COOKIE = "techaro.lol-anubis-auth"
local routes = {}

local function url_safe(value)
    return (value:gsub("%+", "-"):gsub("/", "_"))
end

-- A fixture signature over "header.payload"; Anubis's real one is EdDSA.
function _M.sign(signed)
    return url_safe(ngx.encode_base64(ngx.hmac_sha1("fixture-anubis-key", signed), true))
end

-- A pass cookie value naming one solved challenge, and its signed part.
function _M.pass(challenge)
    local signed = "eyJhbGciOiJFZERTQSJ9."
        .. url_safe(ngx.encode_base64(json.encode({challenge = challenge}), true))
    return signed .. "." .. _M.sign(signed), signed
end

-- Like Anubis: only the first cookie with the exact configured name counts,
-- and surrounding double quotes are removed before it is verified.
function _M.check()
    for pair in string.gmatch(ngx.var.http_cookie or "", "[^;]+") do
        local name, value = string.match(pair, "^%s*([^=]-)=(.-)%s*$")
        if name == ANUBIS_COOKIE then
            value = string.match(value, '^"(.*)"$') or value
            local signed, signature = string.match(value, "^(.+)%.([^.]+)$")
            return ngx.exit(signed and signature == _M.sign(signed) and 200 or 401)
        end
    end
    return ngx.exit(401)
end

function _M.init()
    package.loaded["apisix.core"] = {
        json = json,
        request = {
            header = function(_, name) return ngx.req.get_headers(64)[name] end,
            set_header = function(_, name, value) ngx.req.set_header(name, value) end,
        },
        schema = {check = function() return true end},
    }
    package.loaded["depositar_identity"] = dofile(
        "/source/src/depositarai/operations/deployment/public_entry/identity.lua")
    -- Each rendered route's functions, in APISIX's order.
    for _, route in ipairs(assert(json.decode(os.getenv("DEPOSITAR_TEST_ROUTES")))) do
        local phases = {}
        for index, source in ipairs(route.functions) do
            phases[index] = assert(loadstring(source))()
        end
        for _, method in ipairs(route.methods) do
            routes[method .. " " .. route.uri] = phases
        end
    end
end

-- Answer as the website would see the request: its headers, as JSON.
function _M.gateway()
    ngx.header["X-Test-Reached"] = "gateway"
    ngx.header["Content-Type"] = "application/json"
    local phases = routes[ngx.req.get_method() .. " " .. ngx.var.uri]
    if not phases then return ngx.exit(404) end
    local ctx = {var = {remote_addr = ngx.var.remote_addr}}
    for _, phase in ipairs(phases) do
        local status, body = phase(nil, ctx)
        if status then
            ngx.status = status
            return ngx.print(json.encode(body))
        end
    end
    ngx.print(json.encode({headers = ngx.req.get_headers(100)}))
end

return _M
