if ARGV[3] ~= '' and redis.call('GET', KEYS[2]) ~= ARGV[3] then
    return -1
end
if redis.call('GET', KEYS[1]) ~= ARGV[1] then return 0 end
if redis.call('PTTL', KEYS[1]) <= 0 then return 0 end
-- Only a committed turn supersedes the previous reply. An overview
-- changes the record in place and keeps the reply of the same turn.
local previous = KEYS[3] and cjson.decode(ARGV[1]).snapshot_id
redis.call('SET', KEYS[1], ARGV[2], 'XX', 'KEEPTTL')
if KEYS[3] then redis.call('DEL', KEYS[3], KEYS[4]) end
if type(previous) == 'string' then
    redis.call('DEL', KEYS[1] .. ':reply:' .. previous)
end
return 1
