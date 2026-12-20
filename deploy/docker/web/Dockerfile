# syntax=docker/dockerfile:1.18.0@sha256:dabfc0969b935b2080555ace70ee69a5261af8a8f1b4df97b9e7fbcf6722eddf
# check=error=true

FROM scratch AS context-inventory
COPY . /ctx/

FROM ghcr.io/astral-sh/uv:0.11.33@sha256:77280f2f771df71f90786c314fe1bbc1e023feac652969bbf139c280babf2eb7 AS uv-base
FROM scratch AS uv
COPY --from=uv-base /uv /uv

FROM python:3.13.18-slim-bookworm@sha256:f0fa218d5b06f9b9235024fa061cde2cb141f726de52134471053d2d9b5324a3 AS web-python-base
FROM web-python-base AS web
# Apply the Bookworm security updates until the pinned Python base includes them.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        login=1:4.13.1+dfsg1-0+deb12u1 passwd=1:4.13.1+dfsg1-0+deb12u1 \
        bsdutils=1:2.38.1-5+deb12u4 libblkid1=2.38.1-5+deb12u4 \
        libmount1=2.38.1-5+deb12u4 libsmartcols1=2.38.1-5+deb12u4 \
        libuuid1=2.38.1-5+deb12u4 mount=2.38.1-5+deb12u4 \
        util-linux=2.38.1-5+deb12u4 util-linux-extra=2.38.1-5+deb12u4 \
        libc-bin=2.36-9+deb12u15 libc6=2.36-9+deb12u15 \
        libpam-modules=1.5.2-6+deb12u3 libpam-modules-bin=1.5.2-6+deb12u3 \
        libpam-runtime=1.5.2-6+deb12u3 libpam0g=1.5.2-6+deb12u3 \
        libzstd1=1.5.4+dfsg2-5+deb12u1 zlib1g=1:1.2.13.dfsg-1+deb12u1 \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN --mount=from=uv,source=/uv,target=/usr/local/bin/uv \
    --mount=from=context-inventory,source=/ctx/dependencies,target=/deps \
    uv export --quiet --no-cache --project /deps --frozen --no-python-downloads --only-group api -o /tmp/api.lock \
    && uv export --quiet --no-cache --project /deps --frozen --no-python-downloads --only-group api --only-group web -o /tmp/web.lock \
    && pip install --no-cache-dir --require-hashes --only-binary=:all: -r /tmp/web.lock
# Package installation is complete. Omit pip and its bundled bootstrap wheel.
RUN python -m pip uninstall -y pip && rm -rf /usr/local/lib/python3.13/ensurepip
# The web entrypoint uses neither SQLite nor Python's curses extensions.
RUN dpkg --purge libsqlite3-0 libncursesw6 \
    && rm /usr/local/lib/python3.13/lib-dynload/_sqlite3.*.so \
          /usr/local/lib/python3.13/lib-dynload/_curses.*.so \
          /usr/local/lib/python3.13/lib-dynload/_curses_panel.*.so
RUN --mount=type=bind,from=context-inventory,source=/ctx/search,target=/sources \
    cp -a /sources/. /app/search/ \
    && cp /tmp/web.lock /app/search/web/requirements.lock
ARG SOURCE_REVISION=development
LABEL org.opencontainers.image.revision=$SOURCE_REVISION
LABEL io.depositar.ai.public-entry.version="4"
LABEL io.depositar.ai.native-public.version="1"
LABEL io.depositar.ai.conversation.version="20"
ENV SOURCE_REVISION=$SOURCE_REVISION
USER 1000:1000
CMD ["python", "-m", "uvicorn", "search.web.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--no-access-log", "--no-proxy-headers", "--limit-concurrency", "32", "--timeout-keep-alive", "5", "--timeout-graceful-shutdown", "130"]
