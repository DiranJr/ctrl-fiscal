# syntax=docker/dockerfile:1
# Fonte oficial fixada; sem acompanhar main automaticamente.
FROM eclipse-temurin:25-jdk AS build
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates && rm -rf /var/lib/apt/lists/*
WORKDIR /src
RUN git init . && git remote add origin https://github.com/ReceitaFederal/calculadora-rtc-regime-regular.git \
    && git fetch --depth 1 origin 0d4b073da96db8d015e50736d1552bbc7623224e \
    && git checkout --detach FETCH_HEAD
RUN mkdir -p calculadora/db && chmod +x mvnw \
    && ./mvnw flyway:migrate -Dflyway.configFiles=./flyway/flyway-pro.conf --batch-mode --errors \
    && ./mvnw --batch-mode clean package
FROM eclipse-temurin:25-jre
WORKDIR /opt/rtc
COPY --from=build /src/target/api-regime-geral.jar ./app.jar
COPY --from=build /src/calculadora/db/calculadora-pro.db ./calculadora/db/calculadora-pro.db
COPY --from=build /src/LICENSE ./LICENSE.receitafederal
USER 10001:10001
ENV JAVA_TOOL_OPTIONS="-XX:MaxRAMPercentage=65 -XX:ActiveProcessorCount=2"
ENTRYPOINT ["java", "-Dspring.profiles.active=offline", "-jar", "app.jar"]
LABEL org.opencontainers.image.source="https://github.com/ReceitaFederal/calculadora-rtc-regime-regular" \
      br.gov.receitafederal.rtc.revision="0d4b073da96db8d015e50736d1552bbc7623224e"
