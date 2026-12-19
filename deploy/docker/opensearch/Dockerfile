ARG OPENSEARCH_BASE_IMAGE=ghcr.io/codelibs/fess-opensearch:3.10.1@sha256:d8475fc8e0169c7a266ecd2c8602cee853d44d4f0576a310ae57bd0c453e8a6f
FROM ${OPENSEARCH_BASE_IMAGE}

USER root
# The pinned upstream base predates the Amazon Linux shadow-utils update.
RUN dnf -y --releasever=2023.12.20261215 upgrade \
        'shadow-utils-2:4.9-12.amzn2023.0.5' \
    && test "$(rpm -q --qf '%{EPOCHNUM}:%{VERSION}-%{RELEASE}' shadow-utils)" \
        = '2:4.9-12.amzn2023.0.5' \
    && dnf clean all
COPY --chown=root:root opensearch_healthcheck.py /usr/local/bin/depositar-opensearch-healthcheck.py
# OpenSearch's startup wrapper otherwise tries to create this file under
# config. Bake an empty keystore into the immutable image so the runtime root
# filesystem can remain read-only. The upstream config contains this
# placeholder even though the catalog mounts its own opensearch.yml.
RUN set -eu; \
    FESS_DICTIONARY_PATH=/usr/share/opensearch/config/dictionary/ \
      /usr/share/opensearch/bin/opensearch-keystore create >/dev/null 2>&1; \
    test -s /usr/share/opensearch/config/opensearch.keystore; \
    chown root:root /usr/share/opensearch/config/opensearch.keystore; \
    chmod 0444 /usr/share/opensearch/config/opensearch.keystore; \
    chmod 0555 /usr/local/bin/depositar-opensearch-healthcheck.py \
    && chmod 0755 /usr/share/opensearch \
    && chmod 0755 /usr/share/opensearch/plugins/opensearch-security/tools/hash.sh \
    && chmod -R a+rX /usr/share/opensearch/config

# Compose overrides this with the invoking non-root host UID/GID. Keeping the
# upstream OpenSearch UID as the image default makes direct runs non-root.
USER 1000:1000
