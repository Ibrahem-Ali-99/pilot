FROM node:22-bookworm-slim AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY web/ ./
RUN npm run build

FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PLAYWRIGHT_BROWSERS_PATH=/opt/pw-browsers PIP_NO_CACHE_DIR=1
WORKDIR /app
COPY infra/compose/requirements.txt /tmp/requirements.txt
RUN apt-get update && apt-get install -y --no-install-recommends libatomic1 && pip install -r /tmp/requirements.txt && playwright install --with-deps chromium && rm -rf /var/lib/apt/lists/* \
 && groupadd -g 10001 pilot && useradd -u 10001 -g 10001 -m -s /usr/sbin/nologin pilot && chmod -R a+rX /opt/pw-browsers
RUN mkdir -p /data /var/pilot/evidence && chown 10001:10001 /data /var/pilot/evidence
COPY src /app/src
COPY apps /app/apps
COPY --from=web /web/dist /app/web_dist
COPY sandbox /app/sandbox
COPY infra/alembic.ini /app/infra/alembic.ini
COPY infra/migrations /app/infra/migrations
ENV PYTHONPATH=/app/src:/app
USER 10001:10001
