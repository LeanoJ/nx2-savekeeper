FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    DATA_DIR=/data \
    PUID=99 \
    PGID=100 \
    UMASK=022 \
    TZ=Etc/UTC

RUN apt-get update \
    && apt-get install -y --no-install-recommends tzdata \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip install . && rm -rf /app/src /app/build

COPY docker/entrypoint.sh /usr/local/bin/entrypoint.sh
RUN chmod 755 /usr/local/bin/entrypoint.sh

VOLUME /data
EXPOSE 8080

HEALTHCHECK --interval=60s --timeout=15s --start-period=90s --retries=3 CMD ["savekeeper", "health"]

ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["run"]

LABEL org.opencontainers.image.title="nx2-savekeeper" \
      org.opencontainers.image.description="Versioned backups of nx2-flow game saves from a Switch 2, over FTP or the Transfer screen" \
      org.opencontainers.image.source="https://github.com/LeanoJ/nx2-savekeeper" \
      org.opencontainers.image.licenses="MIT"
