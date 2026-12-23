# syntax=docker/dockerfile:1.18.0@sha256:dabfc0969b935b2080555ace70ee69a5261af8a8f1b4df97b9e7fbcf6722eddf
# check=error=true

FROM node:24.24.0-bookworm-slim@sha256:115c0283a4266dd3efe6c0cd3841738842d8fd66fb8b4fd2eebbaee2ff7d27b8 AS node-base
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN --mount=type=bind,source=scripts/ci/install/install-npm.sh,target=/tmp/install-npm.sh \
    bash /tmp/install-npm.sh /web
COPY web/ ./
RUN npm run build

FROM scratch AS context-inventory
COPY . /ctx/

FROM nginx:1.30.9-alpine@sha256:f4d899d80aace5e118306956588eb256be0a1bcac97058d98e4788cd1c9082d5 AS runtime-base
# Patch the Alpine packages until the pinned nginx base includes the fix.
RUN --mount=type=bind,source=scripts/ci/install/install-os-packages.sh,target=/tmp/install-os-packages.sh \
    --mount=type=bind,source=scripts/ci/install/os-packages/alpine.packages,target=/tmp/os-packages \
    sh /tmp/install-os-packages.sh /tmp/os-packages nginx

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
