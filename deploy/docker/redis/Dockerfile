# Both pinned Redis tags still ship BusyBox from before the Alpine 3.22 fix.
FROM redis:8.4.10-alpine@sha256:0c0e8ac24792a847348f32f0f319315f450ce05b497cc5ca73aaaa60021e3b45 AS session-redis
RUN apk add --no-cache \
    'busybox>=1.37.0-r24' 'busybox-binsh>=1.37.0-r24' 'ssl_client>=1.37.0-r24'

# Build the patched rollback variant while CI still gates Compose Redis.
FROM redis:8.4.2-alpine@sha256:e1b6db24cb4fdd89f4bc9be09f671ea3bec92fbd7042554f76c34aa2be9b59ad AS compose-redis
RUN apk add --no-cache \
    'busybox>=1.37.0-r24' 'busybox-binsh>=1.37.0-r24' 'ssl_client>=1.37.0-r24'
