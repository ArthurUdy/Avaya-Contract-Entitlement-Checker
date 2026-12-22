FROM ubuntu:26.04

RUN apt-get update && apt-get install -y --no-install-recommends \
      ca-certificates \
      curl \
      openssl \
      python3-fastapi \
      python3-uvicorn \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY config /app/config
COPY app /app/app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    CONTRACT_CHECKER_CONFIG_DIR=/app/config

USER 1000:1000

EXPOSE 8443

CMD ["python3", "-m", "uvicorn", "app.main:app", \
     "--host", "0.0.0.0", \
     "--port", "8443", \
     "--ssl-certfile", "/certs/server.crt", \
     "--ssl-keyfile", "/certs/server.key", \
     "--no-proxy-headers", \
     "--no-access-log", \
     "--limit-concurrency", "128"]
