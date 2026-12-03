# BenchDesk agent image: FastAPI agent + prebuilt React UI.
# Build from the repo root:  docker build -f docker/Dockerfile -t benchdesk:local .

# The UI is plain static files: build it once on the build machine's own platform,
# even when the final image is made for ARM (Apple Silicon) too.
FROM --platform=$BUILDPLATFORM node:20-alpine AS ui
WORKDIR /ui
COPY ui/package.json ui/package-lock.json* ./
RUN npm ci --no-audit --no-fund || npm install --no-audit --no-fund
COPY ui/ ./
RUN npm run build

FROM python:3.12-slim
LABEL org.opencontainers.image.title="BenchDesk" \
      org.opencontainers.image.description="Frappe benches on your laptop: one command, then a browser UI" \
      org.opencontainers.image.source="https://github.com/dharm72/benchdesk" \
      org.opencontainers.image.licenses="MIT"
ENV PYTHONUNBUFFERED=1 \
    BENCHDESK_DATA=/data \
    BENCHDESK_UI=/app/ui \
    BENCHDESK_PORT=8800
WORKDIR /app
# git: checks that custom app repos and branches exist before a bench is created
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/*
COPY agent/requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY agent/benchdesk ./benchdesk
COPY --from=ui /ui/dist ./ui
VOLUME ["/data"]
EXPOSE 8800
HEALTHCHECK --interval=30s --timeout=3s CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8800/api/health')"
CMD ["python", "-m", "benchdesk.main"]
