# syntax=docker/dockerfile:1.18.0@sha256:dabfc0969b935b2080555ace70ee69a5261af8a8f1b4df97b9e7fbcf6722eddf
# check=error=true

# The Ollama 0.40.21 and 0.40.22 tags still ship the vulnerable Noble packages.
FROM ollama/ollama:0.40.21@sha256:8079c3b9ed3c128e1eb2f5f59157f5ad895b7050eb8a9fcd4c06f496b282c3fd AS filtered-embedding-base
FROM filtered-embedding-base AS filtered-embedding
RUN apt-get -o APT::Update::Error-Mode=any update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends --only-upgrade \
        'login=1:4.13+dfsg1-4ubuntu3.4' 'passwd=1:4.13+dfsg1-4ubuntu3.4' \
    && rm -rf /var/lib/apt/lists/*

FROM ollama/ollama:0.40.22@sha256:d7edb5650ebf7affccf385e66c64dd65c73bb4d49b8d56f9d1250f5873ffcc06 AS scope-model-base
FROM scope-model-base AS scope-model
RUN apt-get -o APT::Update::Error-Mode=any update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends --only-upgrade \
        'login=1:4.13+dfsg1-4ubuntu3.4' 'passwd=1:4.13+dfsg1-4ubuntu3.4' \
    && rm -rf /var/lib/apt/lists/*
