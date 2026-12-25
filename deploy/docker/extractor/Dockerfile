# syntax=docker/dockerfile:1.18.0@sha256:dabfc0969b935b2080555ace70ee69a5261af8a8f1b4df97b9e7fbcf6722eddf
# check=error=true

FROM eclipse-temurin:21-jdk-jammy@sha256:22f88be5b263ffcbe2e2d70eeea13478a6010736146194f0bfb7f68d91d5bbf1 AS temurin-base

# Hosted builds can override this empty context with previously shipped JARs.
FROM scratch AS extractor-jar-cache

FROM temurin-base AS downloads
RUN --mount=type=bind,from=extractor-jar-cache,target=/jar-cache \
    --mount=type=bind,source=deploy/docker/extractor/install-jars.sh,target=/build/install-jars.sh \
    --mount=type=bind,source=deploy/docker/extractor/jars.lock,target=/build/jars.lock \
    bash /build/install-jars.sh /lib-jars /jar-cache

FROM temurin-base AS compiler
COPY --from=downloads /lib-jars/ /lib-jars/
COPY deploy/docker/extractor/Main.java deploy/docker/extractor/Service.java /source/
RUN --network=none javac --release 21 -proc:none -encoding UTF-8 -cp '/lib-jars/*' -d /classes /source/Main.java /source/Service.java

FROM temurin-base
USER root
COPY --from=downloads --chown=root:root /lib-jars/ /opt/depositarai-extractor/lib/
COPY --from=compiler --chown=root:root /classes/ /opt/depositarai-extractor/classes/
COPY --chown=root:root deploy/docker/extractor/log4j2.xml /opt/depositarai-extractor/log4j2.xml
RUN --network=none test -x /usr/bin/timeout && test -x /usr/bin/prlimit && chmod -R a=rX /opt/depositarai-extractor
USER 1001:1001
ENTRYPOINT ["/usr/bin/timeout", "--signal=TERM", "--kill-after=5s", "25s", "/opt/java/openjdk/bin/java", "-Xmx1400m", "-Djava.io.tmpdir=/tmp", "-Duser.home=/tmp", "-Dlog4j2.configurationFile=/opt/depositarai-extractor/log4j2.xml", "-cp", "/opt/depositarai-extractor/classes:/opt/depositarai-extractor/lib/*", "org.depositarai.extractor.Main"]
