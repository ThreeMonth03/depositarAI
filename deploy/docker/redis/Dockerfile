# syntax=docker/dockerfile:1.18.0@sha256:dabfc0969b935b2080555ace70ee69a5261af8a8f1b4df97b9e7fbcf6722eddf
# check=error=true

# The pinned Redis image ships BusyBox from before the Alpine 3.22 fix.
FROM redis:8.4.10-alpine@sha256:0c0e8ac24792a847348f32f0f319315f450ce05b497cc5ca73aaaa60021e3b45 AS redis-base
FROM redis-base AS session-redis
RUN apk add --no-cache \
    'busybox>=1.37.0-r24' 'busybox-binsh>=1.37.0-r24' 'ssl_client>=1.37.0-r24'
