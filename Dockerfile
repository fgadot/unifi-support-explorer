# UniFi Support Explorer — container image
#   docker run -d -p 127.0.0.1:8765:8765 -v usx-cache:/cache -v "$HOME/Downloads:/bundles:ro" \
#     ghcr.io/fgadot/unifi-support-explorer:latest
FROM python:3.14-slim

LABEL org.opencontainers.image.title="UniFi Support Explorer" \
      org.opencontainers.image.description="Read, index and search UniFi OS support files by device and by log" \
      org.opencontainers.image.source="https://github.com/fgadot/unifi-support-explorer" \
      org.opencontainers.image.licenses="MIT"

# /cache  : search indexes, uploaded bundles, settings, and versions installed by the built-in updater
# /bundles: mount the folder holding your support files here (read-only is fine)
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    USX_CACHE=/cache \
    USX_BUNDLE_DIRS=/bundles \
    USX_INSTALL_ROOT=/cache/app \
    USX_HOST=0.0.0.0 \
    USX_PORT=8765 \
    USX_NO_BROWSER=1

RUN useradd --uid 1000 --create-home usx \
 && mkdir -p /cache /bundles /opt/usx/app \
 && chown usx:usx /cache

COPY --chown=root:root usx /opt/usx/app/usx
COPY --chown=root:root docker/entrypoint.py /opt/usx/entrypoint
RUN chmod 0755 /opt/usx/entrypoint \
 && python -c "import sqlite3; sqlite3.connect(':memory:').execute('create virtual table t using fts5(x)')"

USER usx
VOLUME ["/cache"]
EXPOSE 8765
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8765/api/version', timeout=4)" || exit 1

ENTRYPOINT ["/opt/usx/entrypoint"]
CMD ["serve"]
