FROM python:3.12-slim AS unfs3-build
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates git build-essential \
       autoconf automake pkg-config flex bison libtirpc-dev \
    && rm -rf /var/lib/apt/lists/*
RUN git clone -q --depth 1 --branch unfs3-0.11.0 https://github.com/unfs3/unfs3.git /src \
    && cd /src \
    && ./bootstrap \
    && ./configure --prefix=/usr --sysconfdir=/etc \
    && make -j2 \
    && make install DESTDIR=/out

FROM python:3.12-slim
LABEL org.opencontainers.image.source="https://github.com/Mikec78660/controlarr"

RUN apt-get update \
    && apt-get install -y --no-install-recommends skopeo ca-certificates rpcbind \
    && rm -rf /var/lib/apt/lists/*
COPY --from=unfs3-build /out/usr/sbin/unfsd /usr/sbin/unfsd
COPY installer/controlarr-start.sh /usr/local/bin/controlarr-start.sh
RUN chmod 755 /usr/local/bin/controlarr-start.sh \
    && mkdir -p /var/lib/controlarr/backups

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
COPY web ./web

ENV CONTROLARR_DB=/data/controlarr.db WEB_DIR=/app/web CONTROLARR_BACKUP_ROOT=/var/lib/controlarr/backups
VOLUME ["/data"]
EXPOSE 8080 2049
CMD ["/usr/local/bin/controlarr-start.sh"]
