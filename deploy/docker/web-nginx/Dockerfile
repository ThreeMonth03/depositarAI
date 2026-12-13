FROM node:24.24.0-bookworm-slim@sha256:115c0283a4266dd3efe6c0cd3841738842d8fd66fb8b4fd2eebbaee2ff7d27b8 AS assets
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci --ignore-scripts --no-audit --no-fund
COPY web/index.html web/tsconfig.json web/vite.config.ts ./
COPY web/src ./src
COPY web/public ./public
RUN npm run build

FROM nginx:1.30.4-alpine@sha256:dc5069ad14f19660b141b21236140b91656bf89bbc3e2417c70ae650cd66104c
COPY deploy/config/web-nginx/nginx.conf deploy/config/web-nginx/http.conf \
    deploy/config/web-nginx/website.conf deploy/config/web-nginx/website-private.conf \
    deploy/config/web-nginx/website-server.conf \
    deploy/config/web-nginx/website-static.conf deploy/config/web-nginx/public-website.conf \
    deploy/config/web-nginx/intranet-allow.conf /etc/nginx/
COPY --from=assets /web/dist /app/web-dist/
ARG SOURCE_REVISION=development
LABEL org.opencontainers.image.revision=$SOURCE_REVISION
LABEL io.depositar.ai.frontend.version="1"
LABEL io.depositar.ai.public-entry.version="4"
LABEL io.depositar.ai.native-public.version="3"
USER 1000:1000
ENTRYPOINT ["nginx"]
CMD ["-g", "daemon off;"]
