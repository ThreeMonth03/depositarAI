-- Revoke first. Redis can reject an allocating first write at maxmemory,
-- and an error advancing the generation must leave the token revoked.
local function forget(record, generation, indexes)
    local saved = redis.call('GET', record)
    redis.call('DEL', record, record .. ':turn', record .. ':attempts',
        record .. ':cache-generation', record .. ':feedback',
        record .. ':reply:help', record .. ':extensions')
    for index in pairs(indexes) do
        redis.call('ZREM', index, record)
    end
    local reply = saved and cjson.decode(saved).snapshot_id
    if type(reply) == 'string' then
        redis.call('DEL', record .. ':reply:' .. reply)
    end
    local current = redis.call('GET', generation) or '0'
    redis.call('SET', generation, string.format('%.0f', tonumber(current) + 1))
end
