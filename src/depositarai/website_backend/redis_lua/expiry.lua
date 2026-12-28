local function expires_at(ttl)
    local now = redis.call('TIME')
    local ms = now[1] * 1000 + math.floor(now[2] / 1000)
    return ms + ttl
end
