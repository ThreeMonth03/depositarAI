FROM python:3.13.18-slim-bookworm@sha256:f0fa218d5b06f9b9235024fa061cde2cb141f726de52134471053d2d9b5324a3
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
COPY search/api/requirements.lock /tmp/api.lock
COPY search/web/requirements.lock /tmp/web.lock
RUN pip install --no-cache-dir --require-hashes --only-binary=:all: -r /tmp/api.lock -r /tmp/web.lock
# Package installation is complete. Omit pip and its bundled bootstrap wheel.
RUN python -m pip uninstall -y pip && rm -rf /usr/local/lib/python3.13/ensurepip
# The web entrypoint uses neither SQLite nor Python's curses extensions.
RUN dpkg --purge libsqlite3-0 libncursesw6 \
    && rm /usr/local/lib/python3.13/lib-dynload/_sqlite3.*.so \
          /usr/local/lib/python3.13/lib-dynload/_curses.*.so \
          /usr/local/lib/python3.13/lib-dynload/_curses_panel.*.so
COPY search/__init__.py search/serialization.py search/secrets.py /app/search/
COPY search/transport/__init__.py search/transport/http.py /app/search/transport/
COPY search/catalog/__init__.py search/catalog/errors.py search/catalog/formats.py \
    search/catalog/policy.py search/catalog/query.py search/catalog/resources.py \
    search/catalog/spatial.py /app/search/catalog/
COPY search/catalog/geo_data/areas.json /app/search/catalog/geo_data/
COPY search/api/__init__.py /app/search/api/
COPY search/api/conversation/__init__.py search/api/conversation/calendar.py \
    search/api/conversation/contract.py search/api/conversation/cues.py \
    search/api/conversation/decisions.py search/api/conversation/time.py /app/search/api/conversation/
COPY search/api/conversation/check/__init__.py search/api/conversation/check/language_cues.py \
    /app/search/api/conversation/check/
COPY search/api/retrieval/__init__.py search/api/retrieval/metadata.py \
    search/api/retrieval/schemas.py /app/search/api/retrieval/
COPY search/api/shared/__init__.py search/api/shared/admission.py \
    search/api/shared/dates.py search/api/shared/schemas.py search/api/shared/stages.py \
    search/api/shared/stage_contract.py /app/search/api/shared/
COPY search/planning/__init__.py search/planning/clock.py \
    search/planning/conditions.py search/planning/contract.py \
    search/planning/predicates.py /app/search/planning/
COPY search/reranker/__init__.py search/reranker/contract.py /app/search/reranker/
COPY search/http /app/search/http/
COPY search/operations/__init__.py /app/search/operations/
COPY search/operations/shared/__init__.py \
    search/operations/shared/private_io.py /app/search/operations/shared/
COPY search/trace/__init__.py search/trace/limits.py search/trace/contract.py \
    search/trace/files.py search/trace/store.py search/trace/worker.py /app/search/trace/
COPY search/web /app/search/web/
COPY web/src/search/public-fields.json /app/web/src/search/
ARG SOURCE_REVISION=development
LABEL org.opencontainers.image.revision=$SOURCE_REVISION
LABEL io.depositar.ai.public-entry.version="4"
LABEL io.depositar.ai.native-public.version="1"
LABEL io.depositar.ai.conversation.version="18"
ENV SOURCE_REVISION=$SOURCE_REVISION
USER 1000:1000
CMD ["python", "-m", "uvicorn", "search.web.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--no-access-log", "--no-proxy-headers", "--limit-concurrency", "32", "--timeout-keep-alive", "5"]
