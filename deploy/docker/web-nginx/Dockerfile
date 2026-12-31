# syntax=docker/dockerfile:1.18.0@sha256:dabfc0969b935b2080555ace70ee69a5261af8a8f1b4df97b9e7fbcf6722eddf
# check=error=true

FROM node:24.24.0-bookworm-slim@sha256:57701ab7c5e907b8a28c043c4ae5dad66156fc2016bc05602f07d688cf2c0202 AS node-base
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN --mount=type=bind,source=scripts/ci/install/install-npm.sh,target=/tmp/install-npm.sh \
    bash /tmp/install-npm.sh /web
COPY web/ ./
RUN npm run build

FROM scratch AS context-inventory
COPY . /ctx/

FROM nginx:1.30.9-alpine@sha256:83cc137be6094da4a311e2882a048eb15d463ff06250f4c05dd611d27468bdce AS runtime-base
# Patch the Alpine packages until the pinned nginx base includes the fix.
RUN --mount=type=bind,source=scripts/ci/install/install-os-packages.sh,target=/tmp/install-os-packages.sh \
    --mount=type=bind,source=scripts/ci/install/os-packages/alpine.packages,target=/tmp/os-packages \
    sh /tmp/install-os-packages.sh /tmp/os-packages nginx

FROM runtime-base
COPY deploy/config/web-nginx/ /etc/nginx/
COPY --from=node-base /web/dist /app/web-dist/
COPY skills/ckan-catalog/SKILL.md /app/web-dist/skills/ckan-catalog/SKILL.md
COPY skills/ckan-catalog/catalog.py /app/web-dist/skills/ckan-catalog/catalog.py
COPY LICENSE /usr/share/licenses/depositarai/LICENSE
ARG SOURCE_REVISION=development
LABEL org.opencontainers.image.revision=$SOURCE_REVISION
USER 1000:1000
ENTRYPOINT ["nginx"]
CMD ["-g", "daemon off;"]
