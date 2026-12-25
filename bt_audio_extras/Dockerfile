FROM ghcr.io/home-assistant/base:3.24

RUN apk add --no-cache \
    pulseaudio-utils \
    py3-aiohttp \
    python3

COPY rootfs /
COPY src/ /usr/src/

# Git and some file systems drop the execute bit
RUN chmod +x /etc/s6-overlay/s6-rc.d/bt-audio-extras/run \
    && mkdir -p /root/.config/pulse

ARG BUILD_VERSION=dev
ENV BUILD_VERSION="${BUILD_VERSION}" \
    PYTHONPATH="/usr/src" \
    PYTHONUNBUFFERED="1" \
    PYTHONDONTWRITEBYTECODE="1"

# The Supervisor shows the app as started once this succeeds
HEALTHCHECK --interval=5s --timeout=2s --start-period=10s --retries=3 \
  CMD curl -sf http://127.0.0.1:8099/api/health || exit 1

LABEL \
    io.hass.type="app" \
    io.hass.version="${BUILD_VERSION}" \
    io.hass.arch="aarch64|amd64"
