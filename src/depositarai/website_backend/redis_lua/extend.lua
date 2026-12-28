local ttl = redis.call('PTTL', KEYS[1])
if ttl <= 0 then return -1 end
if redis.call('GET', KEYS[1]) ~= ARGV[1] then return 0 end
if redis.call('GET', KEYS[2]) then return -2 end
local count = redis.call('GET', KEYS[1] .. ':extensions') or '0'
if tonumber(count) + 1 ~= tonumber(ARGV[2]) then return 0 end
if ttl > tonumber(ARGV[3]) then return 0 end
local remaining = ttl + tonumber(ARGV[4])
local expiry = expires_at(remaining)
-- The site index can still contain expired entries. Count without pruning.
local now = expiry - remaining
local after = '(' .. string.format('%.0f', now)
local live = redis.call('ZCOUNT', KEYS[6], after, '+inf')
if 2 * live > tonumber(ARGV[5]) then return -3 end
for i = 6, #KEYS do
    if not redis.call('ZSCORE', KEYS[i], KEYS[1]) then return 0 end
end
for i = 6, #KEYS do
    redis.call('ZADD', KEYS[i], 'XX', expiry, KEYS[1])
    redis.call('PEXPIREAT', KEYS[i], expiry, 'GT')
end
-- The generation, attempt ledger and feedback follow the search.
-- A turn lease or a saved reply must keep its own deadline.
for i = 3, 5 do
    redis.call('PEXPIREAT', KEYS[i], expiry)
end
redis.call('SET', KEYS[1] .. ':extensions', ARGV[2], 'PXAT', expiry)
redis.call('PEXPIREAT', KEYS[1], expiry)
return {expiry, remaining}
