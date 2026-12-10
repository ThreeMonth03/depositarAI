FROM eclipse-temurin:21-jdk-jammy@sha256:4e61d0b3471137e239397789661f6adeaf8db9adcfae45916b22f628c8a32dc0 AS temurin

FROM temurin AS compiler
# The URL and checksum pairs lock the standalone parser classpath. BuildKit
# fetches them as sources so RUN can retain the helper build's network=none.
ADD --checksum=sha256:eb634d93212547b86193a57dc05ef40cbdc8e9751c6c06f8eaa512d117db7bcf \
    https://maven.codelibs.org/org/codelibs/fess/fess-crawler/15.8.0/fess-crawler-15.8.0.jar /lib-jars/fess-crawler-15.8.0.jar
ADD --checksum=sha256:08691fd2e2396252b32f2ed8644a1228b521d1c7d62ef30cb34f35fa411dd09a \
    https://repo.maven.apache.org/maven2/org/codelibs/corelib/0.7.2/corelib-0.7.2.jar /lib-jars/corelib-0.7.2.jar
ADD --checksum=sha256:9f22cdcf9e648eb301525cab78bf325ece370c65c20e961efa1d6abc26985fc0 \
    https://repo.maven.apache.org/maven2/org/apache/tika/tika-core/3.3.1/tika-core-3.3.1.jar /lib-jars/tika-core-3.3.1.jar
ADD --checksum=sha256:32be0e1e76673092f5d12cb790bd2acb6c2ab04c4ea6efc69ea5ee17911c24fe \
    https://repo.maven.apache.org/maven2/org/apache/commons/commons-csv/1.14.1/commons-csv-1.14.1.jar /lib-jars/commons-csv-1.14.1.jar
ADD --checksum=sha256:2b9a7b1f726fb86216dbd2c8321eabe0221dbd5b1be81c18e1cb53811b104758 \
    https://repo.maven.apache.org/maven2/commons-io/commons-io/2.22.0/commons-io-2.22.0.jar /lib-jars/commons-io-2.22.0.jar
ADD --checksum=sha256:d164fe79f262c32d9b18a0b5b2d317d1c27653d5e98fd2b998c24bf901c72ce4 \
    https://repo.maven.apache.org/maven2/commons-codec/commons-codec/1.22.0/commons-codec-1.22.0.jar /lib-jars/commons-codec-1.22.0.jar
ADD --checksum=sha256:7cefa717622330951b4343abf1e5d36bccb11f4ba245d78aaa73251d08fec623 \
    https://repo.maven.apache.org/maven2/org/apache/pdfbox/pdfbox/3.0.7/pdfbox-3.0.7.jar /lib-jars/pdfbox-3.0.7.jar
ADD --checksum=sha256:8149d9897ab504f7a3f3797d552cd8925ef58149b4de3fb470eb46d747e68f86 \
    https://repo.maven.apache.org/maven2/org/apache/pdfbox/fontbox/3.0.7/fontbox-3.0.7.jar /lib-jars/fontbox-3.0.7.jar
ADD --checksum=sha256:b9a838291978069086efbcd1f62b81b9e4a6016e61dd2c68104ee9f4c2ff997b \
    https://repo.maven.apache.org/maven2/org/apache/pdfbox/pdfbox-io/3.0.7/pdfbox-io-3.0.7.jar /lib-jars/pdfbox-io-3.0.7.jar
# PDFBox links these classes even when it rejects a certificate-encrypted PDF.
ADD --checksum=sha256:64d6c5a6121fcd927152dd182cbed39afe0fda641a970d9bcc0c9cb1858b2731 \
    https://repo.maven.apache.org/maven2/org/bouncycastle/bcprov-jdk18on/1.84/bcprov-jdk18on-1.84.jar /lib-jars/bcprov-jdk18on-1.84.jar
ADD --checksum=sha256:c87f16ed9e5ec61bc94151e9f3646ac44e50cd448121ce84367fa4b7ec7ec1bb \
    https://repo.maven.apache.org/maven2/org/bouncycastle/bcpkix-jdk18on/1.84/bcpkix-jdk18on-1.84.jar /lib-jars/bcpkix-jdk18on-1.84.jar
# The crawler's PDF extractor inherits Jackson-backed password configuration.
ADD --checksum=sha256:941ff029bcdb93e83d209ce516c1a7fb8bbac07d0a2fa122f5bf194b2cd7b4f4 \
    https://repo.maven.apache.org/maven2/com/fasterxml/jackson/core/jackson-core/2.22.1/jackson-core-2.22.1.jar /lib-jars/jackson-core-2.22.1.jar
ADD --checksum=sha256:7dcd7e53bec1f56c7ad278bd1ca0840bebcc595d61ce44d6a8439abb75b965b2 \
    https://repo.maven.apache.org/maven2/com/fasterxml/jackson/core/jackson-databind/2.22.1/jackson-databind-2.22.1.jar /lib-jars/jackson-databind-2.22.1.jar
ADD --checksum=sha256:21ddb598807d3a51a876704eb979d9296e1c6a6f47ab1826ff88c6d6a127a2d0 \
    https://repo.maven.apache.org/maven2/com/fasterxml/jackson/core/jackson-annotations/2.22/jackson-annotations-2.22.jar /lib-jars/jackson-annotations-2.22.jar
ADD --checksum=sha256:57928d6e5a6edeb2abd3770a8f95ba44dce45f3b23b7a9dc2b309c581552a78b \
    https://repo.maven.apache.org/maven2/com/google/code/gson/gson/2.11.0/gson-2.11.0.jar /lib-jars/gson-2.11.0.jar
ADD --checksum=sha256:6d7a744e4027649fbb50895df9497d109f98c766a637062fe8d2eabbb3140ba4 \
    https://repo.maven.apache.org/maven2/commons-logging/commons-logging/1.3.5/commons-logging-1.3.5.jar /lib-jars/commons-logging-1.3.5.jar
ADD --checksum=sha256:d3ef575e3e4979678dc01bf1dcce51021493b4d11fb7f1be8ad982877c16a1c0 \
    https://repo.maven.apache.org/maven2/org/slf4j/slf4j-api/1.7.36/slf4j-api-1.7.36.jar /lib-jars/slf4j-api-1.7.36.jar
ADD --checksum=sha256:c4b642a7f047275215de117e0e3847eb2c7711d84a0aa7433e7b3c096daf341d \
    https://repo.maven.apache.org/maven2/org/apache/logging/log4j/log4j-api/2.25.4/log4j-api-2.25.4.jar /lib-jars/log4j-api-2.25.4.jar
ADD --checksum=sha256:10fee2c0485d54fa44ee75d314f6295508f7b932281873db61a91b88073200e6 \
    https://repo.maven.apache.org/maven2/org/apache/logging/log4j/log4j-core/2.25.4/log4j-core-2.25.4.jar /lib-jars/log4j-core-2.25.4.jar
ADD --checksum=sha256:afae6c23a9d77349e3c8a2128903e8d4fabcdefdda0d865300556b23541ac8a3 \
    https://repo.maven.apache.org/maven2/org/apache/logging/log4j/log4j-jcl/2.25.4/log4j-jcl-2.25.4.jar /lib-jars/log4j-jcl-2.25.4.jar
ADD --checksum=sha256:7ac68a0afcc83d54f48d116d79370a43f0a2a6b71b5c1d6dda943bb6a95ddbaa \
    https://repo.maven.apache.org/maven2/org/apache/logging/log4j/log4j-slf4j-impl/2.25.4/log4j-slf4j-impl-2.25.4.jar /lib-jars/log4j-slf4j-impl-2.25.4.jar
COPY deploy/docker/extractor/Main.java /source/Main.java
RUN javac --release 21 -proc:none -encoding UTF-8 -cp '/lib-jars/*' -d /classes /source/Main.java

FROM temurin
USER root
COPY --from=compiler --chown=root:root /lib-jars/ /opt/depositarai-extractor/lib/
COPY --from=compiler --chown=root:root /classes/ /opt/depositarai-extractor/classes/
COPY --chown=root:root deploy/docker/extractor/log4j2.xml /opt/depositarai-extractor/log4j2.xml
RUN test -x /usr/bin/timeout && chmod -R a=rX /opt/depositarai-extractor
USER 1001:1001
ENTRYPOINT ["/usr/bin/timeout", "--signal=TERM", "--kill-after=5s", "25s", "/opt/java/openjdk/bin/java", "-Xmx1400m", "-Djava.io.tmpdir=/tmp", "-Duser.home=/tmp", "-Dlog4j2.configurationFile=/opt/depositarai-extractor/log4j2.xml", "-cp", "/opt/depositarai-extractor/classes:/opt/depositarai-extractor/lib/*", "org.depositarai.extractor.Main"]
