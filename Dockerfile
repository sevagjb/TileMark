# One image for Docker/Dockge and the Home Assistant app. The two small stages below only
# add the architecture label Home Assistant's Supervisor reads (io.hass.arch); Home Assistant
# calls arm64 "aarch64". Docker picks the stage that matches the platform being built.
FROM python:3.13-slim AS base-amd64
LABEL io.hass.arch="amd64"

FROM python:3.13-slim AS base-arm64
LABEL io.hass.arch="aarch64"

FROM base-${TARGETARCH}

ARG VERSION=dev

# io.hass.* labels: what the Supervisor expects on an app image that is not built with
# Home Assistant's own builder (https://contributors.home-assistant.io/apps/guides/dockerfile/).
LABEL org.opencontainers.image.source="https://github.com/sevagjb/TileMark" \
      org.opencontainers.image.description="A tiny self-hosted page for your links, with thumbnails and groups" \
      org.opencontainers.image.licenses="MIT" \
      io.hass.type="app" \
      io.hass.version="${VERSION}"

ENV TILEMARK_VERSION=$VERSION
# TileMark's own registration at Microsoft and Google, for the cloud backup (see "cloud backup"
# in app.py). Empty when you build the image yourself: then that service can't be chosen,
# unless you set your own IDs here or on the container.
ARG ONEDRIVE_CLIENT_ID=""
ARG GOOGLE_CLIENT_ID=""
ARG GOOGLE_CLIENT_SECRET=""
ENV ONEDRIVE_CLIENT_ID=$ONEDRIVE_CLIENT_ID GOOGLE_CLIENT_ID=$GOOGLE_CLIENT_ID GOOGLE_CLIENT_SECRET=$GOOGLE_CLIENT_SECRET
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 DATA_DIR=/data
WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app.py .
COPY pages ./pages

# TileMark runs as this normal user, not as root. The container starts as root only for
# docker-entrypoint.sh, which gives the data folder to this user (or to PUID/PGID) and then
# drops every root right before TileMark starts.
COPY docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
RUN chmod 755 /usr/local/bin/docker-entrypoint.sh \
 && groupadd --gid 1000 tilemark \
 && useradd --uid 1000 --gid 1000 --no-create-home --home-dir /app --shell /usr/sbin/nologin tilemark \
 && command -v setpriv

VOLUME /data
EXPOSE 8080

# Marks the container unhealthy when TileMark stops answering. Docker/Dockge show it, and
# Home Assistant's Supervisor restarts the app when it is unhealthy (its watchdog uses this
# check, so the app's config.yaml needs no "watchdog" line).
HEALTHCHECK --interval=60s --timeout=5s --start-period=30s --retries=3 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=4)"]

ENTRYPOINT ["/usr/local/bin/docker-entrypoint.sh"]
# One worker on purpose: thumbnail fetching runs in a thread pool inside it.
CMD ["gunicorn", "--bind", "0.0.0.0:8080", "--workers", "1", "--threads", "8", "--timeout", "120", "app:app"]
