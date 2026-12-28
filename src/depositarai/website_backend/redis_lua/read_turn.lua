local ttl = redis.call('PTTL', KEYS[1])
return {
    redis.call('GET', KEYS[1]),
    redis.call('GET', KEYS[2]),
    redis.call('GET', KEYS[3]),
    expires_at(ttl),
    ttl,
    redis.call('GET', KEYS[1] .. ':extensions') or '0'
}
