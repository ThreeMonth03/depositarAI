# Product conversation API and its isolated CI target.
FROM python:3.13.18-slim-bookworm@sha256:f0fa218d5b06f9b9235024fa061cde2cb141f726de52134471053d2d9b5324a3 AS runtime
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HAYSTACK_TELEMETRY_ENABLED=false HAYSTACK_CONTENT_TRACING_ENABLED=false
COPY search/api/requirements.lock /tmp/api.lock
COPY search/api/requirements-haystack.lock /tmp/haystack.lock
RUN pip install --no-cache-dir --require-hashes --only-binary=:all: -r /tmp/api.lock -r /tmp/haystack.lock
COPY search/__init__.py search/serialization.py search/secrets.py \
    search/model_policy.py search/request_policy.py search/scope.py \
    search/eligibility.py /app/search/
COPY search/http /app/search/http/
COPY search/transport /app/search/transport/
COPY search/catalog/__init__.py search/catalog/bundle.py search/catalog/codec.py \
    search/catalog/embedding.py search/catalog/errors.py search/catalog/formats.py \
    search/catalog/index_name.py search/catalog/policy.py search/catalog/query.py search/catalog/resources.py \
    /app/search/catalog/
COPY search/catalog/spatial.py /app/search/catalog/
COPY search/catalog/regions.py /app/search/catalog/
COPY search/catalog/metadata.py /app/search/catalog/
COPY search/catalog/region_data/places.tsv /app/search/catalog/region_data/
COPY search/catalog/geo_data/boundaries-0.json.gz.b85 search/catalog/geo_data/areas.json search/catalog/geo_data/regions.json /app/search/catalog/geo_data/
COPY search/api/*.py /app/search/api/
COPY search/api/conversation/*.py /app/search/api/conversation/
COPY search/api/conversation/check/*.py /app/search/api/conversation/check/
COPY search/api/conversation/execute/*.py /app/search/api/conversation/execute/
COPY search/api/conversation/overview/*.py /app/search/api/conversation/overview/
COPY search/api/retrieval/*.py /app/search/api/retrieval/
COPY search/api/shared/*.py /app/search/api/shared/
COPY search/planning /app/search/planning/
COPY search/reranker /app/search/reranker/
COPY search/operations/__init__.py /app/search/operations/
COPY search/operations/shared/__init__.py search/operations/shared/runtime_probe.py /app/search/operations/shared/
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
