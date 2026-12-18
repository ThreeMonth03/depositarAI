# syntax=docker/dockerfile:1.18.0@sha256:dabfc0969b935b2080555ace70ee69a5261af8a8f1b4df97b9e7fbcf6722eddf
# check=error=true

FROM node:26.15.0-bookworm-slim@sha256:4a5807762790d6e489c993634938788d597859e636be4c5219f4f3690119ba2f AS node-base
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci --ignore-scripts --no-audit --no-fund
COPY web/ ./
RUN npm run build

FROM scratch AS context-inventory
COPY . /ctx/

FROM nginx:1.31.0-alpine@sha256:2f07d83bf561b506400dc183b1b2003803e39efbd22451f848adaba14d28c7c7 AS runtime-base
# Patch the Alpine packages until the pinned nginx base includes the fix.
RUN apk add --no-cache \
    busybox=1.37.0-r35 busybox-binsh=1.37.0-r35 ssl_client=1.37.0-r35

FROM runtime-base
COPY deploy/config/web-nginx/ /etc/nginx/
COPY --from=node-base /web/dist /app/web-dist/
ARG SOURCE_REVISION=development
LABEL org.opencontainers.image.revision=$SOURCE_REVISION
LABEL io.depositar.ai.frontend.version="1"
LABEL io.depositar.ai.public-entry.version="4"
LABEL io.depositar.ai.native-public.version="3"
USER 1000:1000
ENTRYPOINT ["nginx"]
CMD ["-g", "daemon off;"]
