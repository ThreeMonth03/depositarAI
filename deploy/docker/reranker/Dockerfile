# Pinned CUDA 12.6 runtime for the Pascal reranker.
FROM pytorch/pytorch:2.14.1-cuda12.6-cudnn9-runtime@sha256:1262abc856a428933c0477b4be87079173a0b087b7691c47fcb396b7b5775c56
USER root
COPY search/reranker/requirements.lock /tmp/reranker-requirements.lock
# Keep the interpreter path used by deployed health checks.
RUN /usr/bin/python3 -m venv --system-site-packages --without-pip /opt/conda \
    && /opt/conda/bin/python -m pip install --no-cache-dir --no-deps \
    --require-hashes --only-binary=:all: -r /tmp/reranker-requirements.lock \
    && /opt/conda/bin/python -m pip check
WORKDIR /app
COPY search/__init__.py search/serialization.py search/secrets.py /app/search/
COPY search/reranker /app/search/reranker/
COPY search/catalog/__init__.py search/catalog/resources.py /app/search/catalog/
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
