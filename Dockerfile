FROM python:3.12-slim
LABEL org.opencontainers.image.source="https://github.com/Mikec78660/controlarr"

RUN apt-get update \
    && apt-get install -y --no-install-recommends skopeo ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
COPY web ./web

ENV CONTROLARR_DB=/data/controlarr.db WEB_DIR=/app/web
VOLUME ["/data"]
EXPOSE 8080
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080"]
