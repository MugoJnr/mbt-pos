FROM python:3.11-slim-bookworm
# MBT-021: the app runs as this unprivileged user, never as root.
RUN groupadd --system --gid 10001 mbt \
 && useradd --system --uid 10001 --gid mbt --home-dir /home/mbt --create-home --shell /usr/sbin/nologin mbt
WORKDIR /app
COPY deploy/requirements-web.txt requirements.txt
RUN pip install --no-cache-dir -r requirements.txt
COPY backend ./backend
COPY licensing/__init__.py licensing/device_transfer.py ./licensing/
COPY web ./web
RUN mkdir -p ./config
COPY config/__init__.py config/deploy.py config/web_config.json ./config/
COPY mbt_paths.py runtime_security.py roles.py version.json ./
COPY deploy/docker_entrypoint.py /usr/local/bin/mbt-entrypoint
# Code stays root-owned and read-only to the app; only data/config are its own.
RUN chmod 0755 /usr/local/bin/mbt-entrypoint \
 && mkdir -p /data \
 && chown -R mbt:mbt /data /app/config
ENV PYTHONPATH=/app
ENV MBT_DATA_ROOT=/data
ENV MBT_ENV=production
ENV PORT=8080
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/api/health', timeout=4)"
# Starts as root only to hand the mounted /data volume (root-owned on Fly,
# and holding files from older root images) to mbt, then drops to mbt for
# good before gunicorn starts. See deploy/docker_entrypoint.py.
ENTRYPOINT ["python", "/usr/local/bin/mbt-entrypoint"]
CMD ["gunicorn", "--bind", "0.0.0.0:8080", "--workers", "2", "--threads", "4", "--timeout", "60", "--access-logfile", "-", "--error-logfile", "-", "backend.app:create_app()"]
