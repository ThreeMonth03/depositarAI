if redis.call('GET', KEYS[1]) ~= ARGV[1] then return 0 end
local ttl = redis.call('PTTL', KEYS[1])
if ttl <= 0 then return 0 end
if redis.call('GET', KEYS[2]) then return 2 end
if ARGV[5] ~= '' then
    local prefix = ARGV[4] .. ':'
    local seen = redis.call('GET', KEYS[4]) or ''
    if string.sub(seen, 1, #prefix) ~= prefix then seen = prefix end
    if string.find(seen, ':' .. ARGV[5] .. ':', 1, true) then return 3 end
    if ARGV[7] == '1' then
        if #seen - #prefix >= 33 * tonumber(ARGV[6]) then return 4 end
        redis.call('SET', KEYS[4], seen .. ARGV[5] .. ':', 'PX', ttl)
    end
end
redis.call('SET', KEYS[2], ARGV[2], 'PX', math.min(ttl, tonumber(ARGV[3])))
-- A session created before generation tracking starts at generation zero.
return {redis.call('GET', KEYS[3]) or '0', expires_at(ttl)}
