# syntax=docker/dockerfile:1
# Fonte oficial fixada; sem acompanhar main automaticamente.
FROM eclipse-temurin:25-jdk AS build
# curl: o mvnw 3.2.0 baixa .mvn/wrapper/maven-wrapper.jar (não versionado na fonte oficial) com wget ou curl.
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates curl && rm -rf /var/lib/apt/lists/*
WORKDIR /src
RUN git init . && git remote add origin https://github.com/ReceitaFederal/calculadora-rtc-regime-regular.git \
    && git fetch --depth 1 origin 0d4b073da96db8d015e50736d1552bbc7623224e \
    && git checkout --detach FETCH_HEAD
RUN mkdir -p calculadora/db && chmod +x mvnw \
    && ./mvnw flyway:migrate -Dflyway.configFiles=./flyway/flyway-pro.conf --batch-mode --errors \
    && ./mvnw --batch-mode clean package
# Biblioteca nativa do sqlite-jdbc extraída no build: em execução o driver a carrega da imagem (somente leitura)
# e não precisa extrair nada em /tmp, que continua tmpfs noexec.
RUN set -eu; arch="$(uname -m)"; \
    case "$arch" in x86_64|aarch64) ;; *) echo "arquitetura sem suporte: $arch" >&2; exit 1 ;; esac; \
    mkdir -p /native /x && cd /x \
    && jar xf /src/target/api-regime-geral.jar BOOT-INF/lib \
    && lib="$(ls BOOT-INF/lib/sqlite-jdbc-*.jar)" \
    && jar xf "$lib" "org/sqlite/native/Linux/$arch/libsqlitejdbc.so" \
    && cp "org/sqlite/native/Linux/$arch/libsqlitejdbc.so" /native/libsqlitejdbc.so \
    && chmod 0555 /native/libsqlitejdbc.so
FROM eclipse-temurin:25-jre
WORKDIR /opt/rtc
COPY --from=build /src/target/api-regime-geral.jar ./app.jar
COPY --from=build /src/calculadora/db/calculadora-pro.db ./calculadora/db/calculadora-pro.db
COPY --from=build /native/libsqlitejdbc.so ./native/libsqlitejdbc.so
COPY --from=build /src/LICENSE ./LICENSE.receitafederal
USER 10001:10001
ENV JAVA_TOOL_OPTIONS="-XX:MaxRAMPercentage=65 -XX:ActiveProcessorCount=2"
ENTRYPOINT ["java", "-Dorg.sqlite.lib.path=/opt/rtc/native", "-Dorg.sqlite.lib.name=libsqlitejdbc.so", \
            "-Dspring.profiles.active=offline", "-jar", "app.jar"]
LABEL org.opencontainers.image.source="https://github.com/ReceitaFederal/calculadora-rtc-regime-regular" \
      br.gov.receitafederal.rtc.revision="0d4b073da96db8d015e50736d1552bbc7623224e"
