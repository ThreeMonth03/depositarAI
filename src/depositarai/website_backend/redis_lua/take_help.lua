if redis.call('GET', KEYS[1]) ~= ARGV[1] or redis.call('GET', KEYS[2]) then
    return false
end
local value = redis.call('GET', KEYS[3])
if value and string.sub(value, 1, #ARGV[2]) == ARGV[2] then
    -- The text is gone after one read. The attempt still shows that it ran.
    redis.call('SET', KEYS[3], ARGV[2], 'KEEPTTL')
    return string.sub(value, #ARGV[2] + 1)
end
return false
