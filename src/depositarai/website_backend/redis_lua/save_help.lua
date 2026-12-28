local ttl = math.min(redis.call('PTTL', KEYS[1]), tonumber(ARGV[3]))
if ttl > 0 and redis.call('GET', KEYS[2]) == ARGV[1] then
    redis.call('SET', KEYS[3], ARGV[2], 'PX', ttl)
end
