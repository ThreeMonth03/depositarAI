# syntax=docker/dockerfile:1.18.0@sha256:dabfc0969b935b2080555ace70ee69a5261af8a8f1b4df97b9e7fbcf6722eddf
# check=error=true

# Pinned CUDA 12.6 runtime for the Pascal reranker.

FROM scratch AS context-inventory
COPY . /ctx/

FROM ghcr.io/astral-sh/uv:0.11.33@sha256:77280f2f771df71f90786c314fe1bbc1e023feac652969bbf139c280babf2eb7 AS uv-base
FROM scratch AS uv
COPY --from=uv-base /uv /uv

FROM pytorch/pytorch:2.14.1-cuda12.6-cudnn9-runtime@sha256:1262abc856a428933c0477b4be87079173a0b087b7691c47fcb396b7b5775c56 AS runtime-base
# The CUDA 12.6 tag still ships the vulnerable Noble packages.
RUN apt-get -o APT::Update::Error-Mode=any update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends --only-upgrade \
        'login=1:4.13+dfsg1-4ubuntu3.4' 'passwd=1:4.13+dfsg1-4ubuntu3.4' \
    && rm -rf /var/lib/apt/lists/*

FROM runtime-base
USER root
# Keep the runtime's interpreter and dependencies inherited from its pinned base.
RUN --mount=from=uv,source=/uv,target=/usr/local/bin/uv \
    --mount=from=context-inventory,source=/ctx/dependencies,target=/deps \
    uv export --quiet --no-cache --project /deps --frozen --no-python-downloads --only-group reranker \
    --no-emit-package certifi --no-emit-package charset-normalizer \
    --no-emit-package filelock --no-emit-package fsspec --no-emit-package idna \
    --no-emit-package numpy --no-emit-package packaging --no-emit-package pyyaml \
    --no-emit-package requests --no-emit-package typing-extensions \
    --no-emit-package urllib3 -o /tmp/reranker-requirements.lock \
    && /usr/bin/python3 -m venv --system-site-packages --without-pip /opt/conda \
    && /opt/conda/bin/python -m pip install --no-cache-dir --no-deps \
    --require-hashes --only-binary=:all: -r /tmp/reranker-requirements.lock \
    && /opt/conda/bin/python -m pip check
WORKDIR /app
COPY search/ /app/search/
RUN cp /tmp/reranker-requirements.lock /app/search/reranker/requirements.lock
ARG SOURCE_REVISION=development
LABEL org.opencontainers.image.revision=$SOURCE_REVISION
# Use eager CUDA kernels for Pascal without compiling on the read-only root.
ENV TORCH_DISABLE_NATIVE_JIT=1
ENV SOURCE_REVISION=$SOURCE_REVISION HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 \
    HF_HUB_DISABLE_TELEMETRY=1 USE_TF=0 USE_FLAX=0 TOKENIZERS_PARALLELISM=false \
    HF_HOME=/tmp/hf PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
USER 65532:65532
HEALTHCHECK --interval=20s --timeout=3s --start-period=60s --retries=5 \
    CMD /opt/conda/bin/python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8001/healthz', timeout=2).close()"
ENTRYPOINT ["/opt/conda/bin/python", "-m", "search.reranker.server"]
