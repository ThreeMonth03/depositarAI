local ttl = redis.call('PTTL', KEYS[1])
if ttl <= 0 then return false end
local choices = cjson.decode(redis.call('GET', KEYS[2]) or '{}')
local previous = choices[ARGV[1]] or ''
if previous ~= ARGV[2] then
    choices[ARGV[1]] = ARGV[2]
    redis.call('SET', KEYS[2], cjson.encode(choices), 'PX', ttl)
end
return previous
