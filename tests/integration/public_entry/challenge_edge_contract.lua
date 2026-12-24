-- Drive the rendered challenge edge as a browser would. Port 8080 is the
-- edge reached directly; port 8081 is a trusted outer proxy that replaces
-- X-Real-IP with the client address it saw (here, X-Test-Client).
local http = require("resty.http")
local json = require("cjson.safe")
local fixture = require("challenge_edge_fixture")

local ORIGIN = "https://search.example.org"
local ANUBIS = "techaro.lol-anubis-auth"

local function guest_cookie(header)
    if type(header) == "table" then header = table.concat(header, "\n") end
    return header and string.match(header, "__Host%-depositar%-guest=[^;]+")
end

local function send(path, options)
    options = options or {}
    local headers = {Host = "search.example.org", Cookie = options.cookie}
    if options.method == "POST" then
        headers["Origin"] = ORIGIN
        headers["Content-Type"] = "application/json"
    end
    for name, value in pairs(options.headers or {}) do headers[name] = value end
    local client = http.new()
    client:set_timeout(5000)
    local response = assert(client:request_uri(
        "http://127.0.0.1:" .. (options.port or 8080) .. path, {
            method = options.method or "GET",
            headers = headers,
            body = options.method == "POST" and "{}" or nil,
        }))
    return {
        status = response.status,
        reached = response.headers["X-Test-Reached"] == "gateway",
        value = json.decode(response.body),
        guest = guest_cookie(response.headers["Set-Cookie"]),
    }
end

-- The gateway asked for a challenge and gave no identity.
local function refused(result, label)
    assert(result.status == 403 and result.reached, label .. ": " .. result.status)
    assert(result.value.error.code == "challenge_required", label)
    assert(result.value.error.verification_path == "/verify", label)
    assert(result.guest == nil, label)
end

-- The website received a guest; return its subject and the request headers.
local function admitted(result, label)
    assert(result.status == 200, label .. ": " .. result.status)
    assert(result.reached, label)
    local headers = result.value.headers
    assert(headers["x-depositar-principal-kind"] == "guest", label)
    assert(headers["x-depositar-access-mode"] == "anonymous", label)
    -- The challenge stays between the edge and the identity adapter.
    assert(headers["x-depositar-challenge"] == nil, label)
    -- Exactly one client network, set by the adapter, and the opaque key the
    -- quota counts it under.
    assert(type(headers["x-depositar-client-network"]) == "string", label)
    assert(type(headers["x-depositar-network-key"]) == "string", label)
    assert(#headers["x-depositar-network-key"] == 64, label)
    assert(#headers["x-depositar-subject"] == 64, label)
    return headers["x-depositar-subject"], headers
end

local pass_a, signed_a = fixture.pass("first")
local pass_b = fixture.pass("second")
local forged = fixture.pass("forged"):gsub("%.[^.]+$", "." .. string.rep("A", 27))
local function anubis(value) return ANUBIS .. "=" .. value end

-- No pass: the gateway asks for the challenge; a browser naming a challenge
-- itself is not believed.
refused(send("/api/access"), "no pass")
refused(send("/api/access", {headers = {["X-Depositar-Challenge"] = signed_a}}),
    "browser challenge header")
-- A failed check sends /api/access on without the pass it had read.
refused(send("/api/access", {cookie = anubis(forged)}), "forged pass")

-- A verified pass creates the guest and its cookie.
local first = send("/api/access", {cookie = anubis(pass_a)})
local guest_a = assert(first.guest, "guest cookie: " .. first.status)
local subject_a = admitted(first, "first pass")
-- The cookie alone carries the guest, and wins over a later pass.
local again = send("/api/access", {cookie = guest_a})
assert(admitted(again, "guest cookie") == subject_a and again.guest == nil)
assert(admitted(send("/api/access", {cookie = guest_a .. "; " .. anubis(pass_b)}),
    "cookie and new pass") == subject_a)
-- Clearing the guest cookie gives no new identity: without a pass the
-- challenge is required, and the same pass returns the same guest.
refused(send("/api/access"), "cleared cookie")
assert(admitted(send("/api/access", {cookie = anubis(pass_a)}), "same pass") == subject_a)
assert(admitted(send("/api/access", {cookie = anubis(pass_b)}), "new pass") ~= subject_a)

-- A pass the edge cannot attribute to the verified cookie counts as none:
-- Anubis checks the first exact name, while a second candidate could be a
-- forgery.
for label, cookie in pairs({
    ["suffixed forgery first"] = ANUBIS .. "-0123abcd=" .. forged .. "; " .. anubis(pass_a),
    ["duplicate name"] = anubis(pass_a) .. "; " .. anubis(forged),
    ["quoted pass"] = ANUBIS .. '="' .. pass_a .. '"',
}) do
    refused(send("/api/access", {cookie = cookie}), label)
end

-- Expensive routes still require the challenge at the edge, and a first
-- turn with a pass but no cookie gets the same guest.
local blocked = send("/api/turn", {method = "POST", cookie = guest_a})
assert(blocked.status == 403 and not blocked.reached, "turn without pass")
assert(blocked.value.error.code == "challenge_required")
assert(not send("/api/session", {method = "POST", cookie = anubis(forged)}).reached)
assert(admitted(send("/api/turn", {method = "POST", cookie = anubis(pass_a)}),
    "first turn") == subject_a)
assert(admitted(send("/api/session", {method = "POST", cookie = guest_a .. "; "
    .. anubis(pass_b)}), "session") == subject_a)
assert(admitted(send("/api/session", {cookie = guest_a}), "session status") == subject_a)
refused(send("/api/session"), "session status without guest")

-- The services behind the edge get at most 256 bytes of the browser's name.
for sent, received in pairs({
    ["Mozilla/5.0 (X11; Linux x86_64)"] = "Mozilla/5.0 (X11; Linux x86_64)",
    [string.rep("<", 8000)] = string.rep("<", 256),
}) do
    local _, seen = admitted(send("/api/access",
        {cookie = guest_a, headers = {["User-Agent"] = sent}}), "browser name")
    assert(seen["user-agent"] == received, "browser name")
end

-- The counted network comes from the trusted proxy's X-Real-IP only; the
-- website receives it once, in place of every copy a browser sent.
local spoofed = {
    ["X-Real-IP"] = "198.51.100.7", ["X-Forwarded-For"] = "198.51.100.8",
    ["Forwarded"] = "for=198.51.100.9",
    ["X-Depositar-Client-Network"] = {"192.0.2.0/24", "2001:db8::/48"},
}
for _, case in ipairs({
    {8080, nil, "127.0.0.0/24", "/api/access", "GET", guest_a},
    {8081, "198.51.100.7", "198.51.100.0/24", "/api/access", "GET", guest_a},
    {8081, "198.51.100.7", "198.51.100.0/24", "/api/turn", "POST", anubis(pass_a)},
    {8081, "2001:db8:abcd:12ff::1", "2001:db8:abcd::/48", "/api/access", "GET",
        guest_a},
    {8081, "2001:db8:abcd:12ff::1", "2001:db8:abcd::/48", "/api/overview", "POST",
        anubis(pass_a)},
    {8081, "2001:db8:abcd:12ff::1", "2001:db8:abcd::/48", "/api/session", "POST",
        anubis(pass_a)},
}) do
    local label = case[4] .. " from " .. case[3]
    local headers = {}
    for name, value in pairs(spoofed) do headers[name] = value end
    headers["X-Test-Client"] = case[2]
    local subject, seen = admitted(send(case[4], {port = case[1], method = case[5],
        cookie = case[6], headers = headers}), label)
    assert(subject == subject_a, label)
    assert(seen["x-depositar-client-network"] == case[3],
        label .. " -> " .. tostring(seen["x-depositar-client-network"]))
    for _, name in ipairs({"x-real-ip", "x-forwarded-for", "forwarded"}) do
        assert(seen[name] == nil, label .. " " .. name)
    end
end
-- A request still from the trusted proxy, which sent no client address, or
-- from one of the entrance's own container networks is counted nowhere.
for _, client in ipairs({false, "10.253.250.20", "10.253.250.62"}) do
    local label = "internal client " .. tostring(client)
    local result = send("/api/access", {port = 8081, cookie = guest_a,
        headers = {["X-Test-Client"] = client or nil}})
    assert(result.status == 503 and result.reached, label .. ": " .. result.status)
    assert(result.value.error.code == "service_unavailable", label)
end
print("challenge edge contracts passed")
