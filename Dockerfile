# ==============================================================================
# Stage 1: Frontend Production Build (Node.js)
# ==============================================================================
FROM node:20-alpine AS frontend-builder

WORKDIR /build/frontend

COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci

COPY frontend/ ./
RUN npm run build

# ==============================================================================
# Stage 2: Python + Playwright Runtime
# ==============================================================================
FROM python:3.12-slim AS runtime

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    QA_AGENT_DB_URL=sqlite:////app/data/qa_agent_runs.sqlite \
    QA_OUTPUT_DIR=/app/artifacts \
    QA_BASELINE_DIR=/app/artifacts/baseline \
    QA_FRONTEND_DIST=/app/frontend/dist \
    QA_AGENT_HEADLESS=true \
    QA_MAX_CONCURRENT_RUNS=2

WORKDIR /app

# Install Python application dependencies cleanly
COPY pyproject.toml requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# Install exact matching Chromium revision and required OS shared libraries
# libatomic1 is required by Playwright's bundled Node driver before install-deps runs
# Placed before application COPY to cache browser downloads across code changes
RUN apt-get update \
    && apt-get install -y --no-install-recommends libatomic1 ca-certificates \
    && python -m playwright install-deps chromium \
    && python -m playwright install chromium \
    && chmod -R a+rX /ms-playwright \
    && rm -rf /var/lib/apt/lists/*

# Copy backend source package and install without duplicating dependencies
COPY qa_agent ./qa_agent
RUN pip install --no-cache-dir --no-deps .

# Copy production React bundle from Stage 1
COPY --from=frontend-builder /build/frontend/dist /app/frontend/dist
RUN chmod -R a+rX /app/frontend/dist

# Create non-root runtime user and persistent storage mount points
RUN groupadd --gid 10001 qaagent \
    && useradd --uid 10001 --gid qaagent --create-home --shell /usr/sbin/nologin qaagent \
    && mkdir -p /app/data /app/artifacts /app/baseline \
    && chown -R qaagent:qaagent /app/data /app/artifacts /app/baseline

USER qaagent

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/health', timeout=3)"]

CMD ["qa-agent", "serve", "--host", "0.0.0.0", "--port", "8080"]
