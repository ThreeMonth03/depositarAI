if redis.call('GET', KEYS[1]) ~= ARGV[1] then return end
if ARGV[2] ~= '' then
    local seen = redis.call('GET', KEYS[2])
    local suffix = ':' .. ARGV[2] .. ':'
    if seen and string.sub(seen, -#suffix) == suffix then
        local previous = string.sub(seen, 1, -#suffix)
        if previous == ARGV[3] .. ':' then
            redis.call('DEL', KEYS[2])
        else
            redis.call('SET', KEYS[2], previous, 'XX', 'KEEPTTL')
        end
    end
end
redis.call('DEL', KEYS[1])
