if redis.call('GET', KEYS[1]) ~= ARGV[1] then return 0 end
if ARGV[2] == '1' and redis.call('GET', KEYS[1] .. ':turn') then return 2 end
local indexes = {}
for i = 3, #KEYS do indexes[KEYS[i]] = true end
forget(KEYS[1], KEYS[2], indexes)
return 1
