# syntax=docker/dockerfile:1.18.0@sha256:dabfc0969b935b2080555ace70ee69a5261af8a8f1b4df97b9e7fbcf6722eddf
# check=error=true

FROM ghcr.io/codelibs/fess-opensearch:3.10.1@sha256:d8475fc8e0169c7a266ecd2c8602cee853d44d4f0576a310ae57bd0c453e8a6f AS opensearch-base
FROM opensearch-base AS opensearch-search

USER root
# Use the first AL2023 snapshot with the second expat fix.
RUN set -- \
        'expat-2.11.0-1.amzn2023.0.2' \
        'glibc-2.34-231.amzn2023.0.8' \
        'glibc-common-2.34-231.amzn2023.0.8' \
        'glibc-minimal-langpack-2.34-231.amzn2023.0.8' \
        'gpgme-1.23.2-183.amzn2023' \
        'krb5-libs-1.21.3-8.amzn2023.0.3' \
        'libyaml-0.2.5-5.amzn2023.0.3' \
        'python3-gpg-1.23.2-183.amzn2023' \
        'sqlite-libs-3.40.0-1.amzn2023.0.10' \
        'python3-3.9.25-1.amzn2023.0.12' \
        'python3-libs-3.9.25-1.amzn2023.0.12' \
    && dnf -y --releasever=2023.12.20261219 upgrade \
        'shadow-utils-2:4.9-12.amzn2023.0.5' "$@" \
    && rpm -q "$@" \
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

# The upstream OpenSearch user. The chart sets its own.
USER 1000:1000
