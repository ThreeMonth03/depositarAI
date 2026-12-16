# Product conversation API and its isolated CI target.
FROM scratch AS context-inventory
COPY . /ctx/

FROM python:3.13.18-slim-bookworm@sha256:f0fa218d5b06f9b9235024fa061cde2cb141f726de52134471053d2d9b5324a3 AS base
# Apply the Bookworm security update until the pinned Python base includes it.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        login=1:4.13.1+dfsg1-0+deb12u1 passwd=1:4.13.1+dfsg1-0+deb12u1 \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HAYSTACK_TELEMETRY_ENABLED=false HAYSTACK_CONTENT_TRACING_ENABLED=false
FROM base AS sources
COPY search/ /app/search/
RUN rm -f /app/search/api/requirements.lock \
    /app/search/api/requirements-haystack.lock \
    /app/search/api/requirements-test.lock

FROM base AS runtime
COPY search/api/requirements.lock /tmp/api.lock
COPY search/api/requirements-haystack.lock /tmp/haystack.lock
RUN pip install --no-cache-dir --require-hashes --only-binary=:all: -r /tmp/api.lock -r /tmp/haystack.lock
COPY --from=sources /app/search/ /app/search/
ARG SOURCE_REVISION=development
LABEL org.opencontainers.image.revision=$SOURCE_REVISION
LABEL io.depositar.ai.conversation.version="18"
ENV SOURCE_REVISION=$SOURCE_REVISION
USER 1000:1000
CMD ["python", "-m", "uvicorn", "search.api.conversation.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--no-access-log", "--no-proxy-headers", "--limit-concurrency", "16"]

FROM runtime AS tests
USER 0:0
RUN --mount=type=bind,source=search/api/requirements-test.lock,target=/tmp/test.lock,readonly \
    pip install --no-cache-dir --require-hashes --only-binary=:all: -r /tmp/test.lock
USER 1000:1000

FROM runtime AS production
