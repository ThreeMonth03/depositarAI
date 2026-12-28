-- Return the oldest session of the index without a running turn, or the
-- refusal.
local function oldest_idle(index)
    -- After a rollback, an older permission list can be without ZRANGE.
    local held = redis.pcall('ZRANGE', index, 0, -1)
    if held.err then return nil, 0 end
    for _, record in ipairs(held) do
        if not redis.call('GET', record .. ':turn') then return record end
    end
    return nil, 3
end

local now = redis.call('TIME')
local ms = now[1] * 1000 + math.floor(now[2] / 1000)
local expiry = ms + tonumber(ARGV[2])
if redis.call('GET', KEYS[1]) then return 2 end
for i = 4, #KEYS do
    redis.call('ZREMRANGEBYSCORE', KEYS[i], '-inf', ms)
end
-- A page that is loaded again has lost its token. Its old session must not
-- keep the visitor out, so the oldest one without a running turn gives way.
local replaced
local freed = {}
if ARGV[3] == '1' and redis.call('ZCARD', KEYS[5]) >= tonumber(ARGV[6]) then
    local refused
    replaced, refused = oldest_idle(KEYS[5])
    if refused then return refused end
    freed = {[KEYS[4]] = true, [KEYS[5]] = true}
    local saved = redis.call('GET', replaced)
    local network = saved and cjson.decode(saved).network
    if type(network) == 'string' then freed[ARGV[4] .. network] = true end
end
-- A refusal must not cost the visitor the old session.
for i = 4, #KEYS do
    local held = redis.call('ZCARD', KEYS[i])
    if freed[KEYS[i]] then held = held - 1 end
    if held >= tonumber(ARGV[i + 1]) then return 0 end
end
if replaced then forget(replaced, KEYS[2], freed) end
local generation = redis.call('GET', KEYS[2]) or '0'
redis.call('SET', KEYS[3], generation, 'PXAT', expiry)
for i = 4, #KEYS do
    redis.call('ZADD', KEYS[i], expiry, KEYS[1])
    redis.call('PEXPIREAT', KEYS[i], expiry, 'NX')
    redis.call('PEXPIREAT', KEYS[i], expiry, 'GT')
end
redis.call('SET', KEYS[1], ARGV[1], 'PXAT', expiry)
return {generation, expiry}
