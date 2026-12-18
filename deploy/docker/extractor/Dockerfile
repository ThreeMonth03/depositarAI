# syntax=docker/dockerfile:1.18.0@sha256:dabfc0969b935b2080555ace70ee69a5261af8a8f1b4df97b9e7fbcf6722eddf
# check=error=true

FROM eclipse-temurin:21-jdk-jammy@sha256:22f88be5b263ffcbe2e2d70eeea13478a6010736146194f0bfb7f68d91d5bbf1 AS temurin-base

# Hosted builds can override this empty context with previously shipped JARs.
FROM scratch AS extractor-jar-cache

FROM temurin-base AS downloads
SHELL ["/bin/bash", "-o", "pipefail", "-c"]
# Retry HTTP failures and successful responses with incorrect bytes.
# Install a JAR only after it matches the reviewed Maven checksum.
RUN --mount=type=bind,from=extractor-jar-cache,target=/jar-cache <<'SH'
set -eu
mkdir /lib-jars
while read -r checksum url; do
    jar="/lib-jars/${url##*/}"
    cached="/jar-cache/${url##*/}"
    if [ -f "$cached" ] && [ ! -L "$cached" ] &&
        printf '%s  %s\n' "$checksum" "$cached" | sha256sum --check --status; then
        cp "$cached" "$jar"
        echo "Using cached JAR: ${jar##*/}"
        continue
    fi
    echo "Downloading pinned JAR: ${jar##*/}"
    for delay in 1 2 4 8 16 0; do
        curl --fail --silent --show-error --location \
            --proto '=https' --proto-redir '=https' --header 'Cache-Control: no-cache' \
            --connect-timeout 10 --max-time 40 --retry-max-time 120 \
            --retry 5 --retry-all-errors --output "$jar.part" "$url"
        if printf '%s  %s\n' "$checksum" "$jar.part" | sha256sum --check --status; then
            mv "$jar.part" "$jar"
            break
        fi
        echo "Maven checksum mismatch: ${jar##*/}" >&2
        if [ "$delay" = 0 ]; then
            exit 1
        fi
        sleep "$delay"
    done
done <<'JAR_PINS'
eb634d93212547b86193a57dc05ef40cbdc8e9751c6c06f8eaa512d117db7bcf https://maven.codelibs.org/org/codelibs/fess/fess-crawler/15.8.0/fess-crawler-15.8.0.jar
08691fd2e2396252b32f2ed8644a1228b521d1c7d62ef30cb34f35fa411dd09a https://repo.maven.apache.org/maven2/org/codelibs/corelib/0.7.2/corelib-0.7.2.jar
9f22cdcf9e648eb301525cab78bf325ece370c65c20e961efa1d6abc26985fc0 https://repo.maven.apache.org/maven2/org/apache/tika/tika-core/3.3.1/tika-core-3.3.1.jar
32be0e1e76673092f5d12cb790bd2acb6c2ab04c4ea6efc69ea5ee17911c24fe https://repo.maven.apache.org/maven2/org/apache/commons/commons-csv/1.14.1/commons-csv-1.14.1.jar
2b9a7b1f726fb86216dbd2c8321eabe0221dbd5b1be81c18e1cb53811b104758 https://repo.maven.apache.org/maven2/commons-io/commons-io/2.22.0/commons-io-2.22.0.jar
d164fe79f262c32d9b18a0b5b2d317d1c27653d5e98fd2b998c24bf901c72ce4 https://repo.maven.apache.org/maven2/commons-codec/commons-codec/1.22.0/commons-codec-1.22.0.jar
7cefa717622330951b4343abf1e5d36bccb11f4ba245d78aaa73251d08fec623 https://repo.maven.apache.org/maven2/org/apache/pdfbox/pdfbox/3.0.7/pdfbox-3.0.7.jar
8149d9897ab504f7a3f3797d552cd8925ef58149b4de3fb470eb46d747e68f86 https://repo.maven.apache.org/maven2/org/apache/pdfbox/fontbox/3.0.7/fontbox-3.0.7.jar
b9a838291978069086efbcd1f62b81b9e4a6016e61dd2c68104ee9f4c2ff997b https://repo.maven.apache.org/maven2/org/apache/pdfbox/pdfbox-io/3.0.7/pdfbox-io-3.0.7.jar
20af26bf6060bb8005cc2389916812c1e0e998dc48d2ced7131b89461b54cff7 https://repo.maven.apache.org/maven2/org/bouncycastle/bcprov-jdk18on/1.85/bcprov-jdk18on-1.85.jar
c9f82b2d4e99c4bbdfccf684e52cc06ea06a0b567bfd0d08f9c5a3f417055996 https://repo.maven.apache.org/maven2/org/bouncycastle/bcpkix-jdk18on/1.85/bcpkix-jdk18on-1.85.jar
8a501126a385b25841915d839508f8a66e2a0dbc8a6709d055ef3b3e852b094c https://repo.maven.apache.org/maven2/com/fasterxml/jackson/core/jackson-core/2.22.3/jackson-core-2.22.3.jar
556db5439e206114346043f68d200497dc96a0bca62a360a81784092ebd0e0a9 https://repo.maven.apache.org/maven2/com/fasterxml/jackson/core/jackson-databind/2.22.3/jackson-databind-2.22.3.jar
21ddb598807d3a51a876704eb979d9296e1c6a6f47ab1826ff88c6d6a127a2d0 https://repo.maven.apache.org/maven2/com/fasterxml/jackson/core/jackson-annotations/2.22/jackson-annotations-2.22.jar
57928d6e5a6edeb2abd3770a8f95ba44dce45f3b23b7a9dc2b309c581552a78b https://repo.maven.apache.org/maven2/com/google/code/gson/gson/2.11.0/gson-2.11.0.jar
6d7a744e4027649fbb50895df9497d109f98c766a637062fe8d2eabbb3140ba4 https://repo.maven.apache.org/maven2/commons-logging/commons-logging/1.3.5/commons-logging-1.3.5.jar
d3ef575e3e4979678dc01bf1dcce51021493b4d11fb7f1be8ad982877c16a1c0 https://repo.maven.apache.org/maven2/org/slf4j/slf4j-api/1.7.36/slf4j-api-1.7.36.jar
c4b642a7f047275215de117e0e3847eb2c7711d84a0aa7433e7b3c096daf341d https://repo.maven.apache.org/maven2/org/apache/logging/log4j/log4j-api/2.25.4/log4j-api-2.25.4.jar
10fee2c0485d54fa44ee75d314f6295508f7b932281873db61a91b88073200e6 https://repo.maven.apache.org/maven2/org/apache/logging/log4j/log4j-core/2.25.4/log4j-core-2.25.4.jar
afae6c23a9d77349e3c8a2128903e8d4fabcdefdda0d865300556b23541ac8a3 https://repo.maven.apache.org/maven2/org/apache/logging/log4j/log4j-jcl/2.25.4/log4j-jcl-2.25.4.jar
7ac68a0afcc83d54f48d116d79370a43f0a2a6b71b5c1d6dda943bb6a95ddbaa https://repo.maven.apache.org/maven2/org/apache/logging/log4j/log4j-slf4j-impl/2.25.4/log4j-slf4j-impl-2.25.4.jar
JAR_PINS
SH

FROM temurin-base AS compiler
COPY --from=downloads /lib-jars/ /lib-jars/
COPY deploy/docker/extractor/Main.java /source/Main.java
RUN --network=none javac --release 21 -proc:none -encoding UTF-8 -cp '/lib-jars/*' -d /classes /source/Main.java

FROM temurin-base
USER root
COPY --from=downloads --chown=root:root /lib-jars/ /opt/depositarai-extractor/lib/
COPY --from=compiler --chown=root:root /classes/ /opt/depositarai-extractor/classes/
COPY --chown=root:root deploy/docker/extractor/log4j2.xml /opt/depositarai-extractor/log4j2.xml
RUN --network=none test -x /usr/bin/timeout && chmod -R a=rX /opt/depositarai-extractor
USER 1001:1001
ENTRYPOINT ["/usr/bin/timeout", "--signal=TERM", "--kill-after=5s", "25s", "/opt/java/openjdk/bin/java", "-Xmx1400m", "-Djava.io.tmpdir=/tmp", "-Duser.home=/tmp", "-Dlog4j2.configurationFile=/opt/depositarai-extractor/log4j2.xml", "-cp", "/opt/depositarai-extractor/classes:/opt/depositarai-extractor/lib/*", "org.depositarai.extractor.Main"]
