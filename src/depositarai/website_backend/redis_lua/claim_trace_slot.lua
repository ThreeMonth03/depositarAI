local ms = expires_at(0)
local expiry = ms + tonumber(ARGV[2])
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', ms)
if redis.call('ZCARD', KEYS[1]) >= tonumber(ARGV[3]) then return 0 end
local claimed = redis.call('ZADD', KEYS[1], 'NX', expiry, ARGV[1])
if claimed == 1 then
    redis.call('PEXPIREAT', KEYS[1], expiry, 'NX')
    redis.call('PEXPIREAT', KEYS[1], expiry, 'GT')
end
return claimed
