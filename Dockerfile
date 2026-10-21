# Stage 1: build the React bundle. Runs once at image build; it has nothing to do
# with uploading captures, which is pure runtime.
FROM node:22-alpine AS web
WORKDIR /app
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

# Stage 2: the runtime. Serves both the JSON API and the built bundle on one port.
FROM python:3.12-slim AS runtime
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    DATA_DIR=/data \
    STATIC_DIR=/srv/static \
    BASE_PATH=""

WORKDIR /srv

COPY backend/requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY backend/app ./app
COPY --from=web /app/dist ./static

# Captures are written at runtime, so the data directory must be writable by the
# unprivileged user the server runs as.
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin app \
    && mkdir -p /data \
    && chown -R app:app /data /srv
USER app

EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import os,urllib.request,sys; base=os.environ.get('BASE_PATH','').strip('/'); base='/'+base if base else ''; sys.exit(0 if urllib.request.urlopen(f'http://127.0.0.1:8080{base}/api/health', timeout=4).status==200 else 1)"

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080"]

# Stage 3: the tests-metiers runner (backend/btests). Built FROM the production
# runtime, so the code under test is the production code byte for byte -- the
# whole point of these tests is to exercise the image that is about to ship, not
# a lookalike of it.
#
# Two additions only. curl, because the replay script the server generates is a
# curl script and python:3.12-slim carries no curl; and the harness itself.
# Production never gets either: compose.yml pins `target: runtime`.
FROM runtime AS btest
USER root
RUN apt-get update \
    && apt-get install -y --no-install-recommends curl ca-certificates \
    && rm -rf /var/lib/apt/lists/*
COPY backend/btests ./btests
USER app
# No HEALTHCHECK and no server: this image runs once and exits with a verdict.
HEALTHCHECK NONE
ENTRYPOINT ["python", "-m", "btests"]
