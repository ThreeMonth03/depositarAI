# syntax=docker/dockerfile:1.18.0@sha256:dabfc0969b935b2080555ace70ee69a5261af8a8f1b4df97b9e7fbcf6722eddf
# check=error=true

# Pinned CUDA 12.6 runtime for the Pascal reranker.

FROM scratch AS context-inventory
COPY . /ctx/

FROM ghcr.io/astral-sh/uv:0.11.33@sha256:77280f2f771df71f90786c314fe1bbc1e023feac652969bbf139c280babf2eb7 AS uv-base
FROM scratch AS uv
COPY --from=uv-base /uv /uv

FROM pytorch/pytorch:2.14.1-cuda12.6-cudnn9-runtime@sha256:1262abc856a428933c0477b4be87079173a0b087b7691c47fcb396b7b5775c56 AS runtime-base
# Nothing here compiles, so the compiler and all header files go. apt also removes
# what only they needed. PyTorch brings the libraries that it uses, such as libgomp.
# The CUDA 12.6 tag still ships the vulnerable Noble packages.
RUN --mount=type=bind,source=scripts/ci/install/install-os-packages.sh,target=/tmp/install-os-packages.sh \
    --mount=type=bind,source=scripts/ci/install/os-packages/noble.packages,target=/tmp/os-packages \
    apt-get purge --yes --auto-remove gcc linux-libc-dev \
    && sh /tmp/install-os-packages.sh /tmp/os-packages runtime

FROM runtime-base
USER root
# Upgrade the PyTorch base wheels in place so pip replaces both code and metadata.
# The isolated service venv shares that wheel directory and its CUDA .pth files.
RUN --mount=from=uv,source=/uv,target=/usr/local/bin/uv \
    --mount=from=context-inventory,source=/ctx/dependencies,target=/deps \
    --mount=from=context-inventory,source=/ctx/scripts/ci/install/install_python_profile.py,target=/build/scripts/ci/install/install_python_profile.py \
    uv export --quiet --no-cache --project /deps --frozen --no-python-downloads --only-group reranker \
    -o /tmp/reranker-requirements.lock \
    && PIP_BREAK_SYSTEM_PACKAGES=1 /usr/bin/python3 -I -B /build/scripts/ci/install/install_python_profile.py \
        --install-export /tmp/reranker-requirements.lock \
    && /usr/bin/python3 -m venv --without-pip /opt/conda \
    && printf '%s\n' 'import site; site.addsitedir("/usr/local/lib/python3.12/dist-packages")' \
        > /opt/conda/lib/python3.12/site-packages/pytorch-base.pth \
    && /opt/conda/bin/python -I -B -m pip check
# Three packages come without the text of their licence. The first two have the
# Apache License, which Ubuntu brings.
RUN set -e; for name in kernels tokenizers; do \
        install -D -m 0644 /usr/share/common-licenses/Apache-2.0 "/usr/share/licenses/$name/LICENSE"; \
    done
COPY deploy/docker/reranker/python-etcd-LICENSE /usr/share/licenses/python-etcd/LICENSE
WORKDIR /app
COPY src/depositarai/ /app/depositarai/
RUN cp /tmp/reranker-requirements.lock /app/depositarai/reranker/requirements.lock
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
ENTRYPOINT ["/opt/conda/bin/python", "-m", "depositarai.reranker.server"]
