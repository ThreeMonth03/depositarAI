local ttl = math.min(redis.call('PTTL', KEYS[1]), tonumber(ARGV[3]))
if ttl <= 0 or redis.call('GET', KEYS[2]) ~= ARGV[1] then return 0 end
while redis.call('LLEN', KEYS[3]) >= tonumber(ARGV[4]) do
    redis.call('DEL', redis.call('RPOP', KEYS[3]))
end
-- Reserve a slot first so even an error in SET cannot leave an uncounted key.
redis.call('LPUSH', KEYS[3], KEYS[4])
local now = redis.call('TIME')
local ms = now[1] * 1000 + math.floor(now[2] / 1000)
redis.call('PEXPIREAT', KEYS[3], ms + tonumber(ARGV[3]))
redis.call('SET', KEYS[4], ARGV[2], 'PX', ttl)
return 1
