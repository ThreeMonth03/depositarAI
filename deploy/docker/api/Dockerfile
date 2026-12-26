# syntax=docker/dockerfile:1.18.0@sha256:dabfc0969b935b2080555ace70ee69a5261af8a8f1b4df97b9e7fbcf6722eddf
# check=error=true

# Product conversation API and its isolated CI target.
FROM scratch AS context-inventory
COPY . /ctx/

FROM ghcr.io/astral-sh/uv:0.11.33@sha256:77280f2f771df71f90786c314fe1bbc1e023feac652969bbf139c280babf2eb7 AS uv-base
FROM scratch AS uv
COPY --from=uv-base /uv /uv

FROM python:3.13.18-slim-bookworm@sha256:f0fa218d5b06f9b9235024fa061cde2cb141f726de52134471053d2d9b5324a3 AS python-base
# Apply the Bookworm security updates until the pinned Python base includes them.
RUN --mount=type=bind,source=scripts/ci/install/install-os-packages.sh,target=/tmp/install-os-packages.sh \
    --mount=type=bind,source=scripts/ci/install/os-packages/bookworm.packages,target=/tmp/os-packages \
    sh /tmp/install-os-packages.sh /tmp/os-packages runtime
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
FROM python-base AS sources
COPY src/depositarai/ /app/depositarai/
COPY deploy/config/opensearch/dictionary/en/stopwords.txt /app/depositarai/words/en/

FROM python-base AS runtime
RUN --mount=from=uv,source=/uv,target=/usr/local/bin/uv \
    --mount=from=context-inventory,source=/ctx/dependencies,target=/deps \
    --mount=from=context-inventory,source=/ctx/scripts/ci/install/install_python_profile.py,target=/build/scripts/ci/install/install_python_profile.py \
    uv export --quiet --no-cache --project /deps --frozen --no-python-downloads --only-group api -o /tmp/api.lock \
    && python -I -B /build/scripts/ci/install/install_python_profile.py --install-export /tmp/api.lock
COPY --from=sources /app/depositarai/ /app/depositarai/
ARG SOURCE_REVISION=development
LABEL org.opencontainers.image.revision=$SOURCE_REVISION
ENV SOURCE_REVISION=$SOURCE_REVISION
USER 1000:1000
CMD ["python", "-m", "uvicorn", "depositarai.api.conversation.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--no-access-log", "--no-proxy-headers", "--limit-concurrency", "16", "--timeout-graceful-shutdown", "130"]

FROM runtime AS tests
USER 0:0
RUN --mount=from=uv,source=/uv,target=/usr/local/bin/uv \
    --mount=from=context-inventory,source=/ctx/dependencies,target=/deps \
    --mount=from=context-inventory,source=/ctx/scripts/ci/install/install_python_profile.py,target=/build/scripts/ci/install/install_python_profile.py \
    uv export --quiet --no-cache --project /deps --frozen --no-python-downloads --only-group api --only-group api-test --only-group lint -o /tmp/test.lock \
    && python -I -B /build/scripts/ci/install/install_python_profile.py --install-export /tmp/test.lock \
    && rm /tmp/test.lock
USER 1000:1000

FROM runtime AS production
# Package installation is complete. Omit pip and its bundled bootstrap wheel.
USER 0:0
RUN python -m pip uninstall -y pip && rm -rf /usr/local/lib/python3.13/ensurepip
USER 1000:1000
