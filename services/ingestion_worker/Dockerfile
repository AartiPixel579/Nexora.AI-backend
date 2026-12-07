# =====================================================================
# Nexora.AI - ingestion worker image (B14), based on the B03 template
#
# Like the web services, but it runs Celery instead of Uvicorn. Build context = repo root,
# so the image can install packages/platform_common.
#   SERVICE_DIR  folder of the service, e.g. services/core   (required)
#   INSTALL_DEV  "true" = also install test tools (local only)
# docker-compose.yml passes both as build args.
# =====================================================================
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_ROOT_USER_ACTION=ignore \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright

ARG SERVICE_DIR
ARG INSTALL_DEV=false

WORKDIR /app

# 1. Shared package (tenant context, request IDs, service tokens)
COPY packages/platform_common /tmp/platform_common
RUN pip install /tmp/platform_common && rm -rf /tmp/platform_common

# 2. The service's libraries (copied before the code, so Docker can reuse
#    this layer when only the code changes)
COPY ${SERVICE_DIR}/requirements.txt ${SERVICE_DIR}/requirements-dev.txt /tmp/
RUN pip install -r /tmp/requirements.txt \
    && if [ "$INSTALL_DEV" = "true" ]; then pip install -r /tmp/requirements-dev.txt; fi \
    && rm /tmp/requirements.txt /tmp/requirements-dev.txt

# 3. Headless Chromium for pages built by JavaScript (scrapy-playwright), with the
#    system libraries it needs. About 400 MB; shared folder so appuser can start it.
#    libatomic1 first: Playwright's own Node.js needs it before it can install anything.
RUN apt-get update \
    && apt-get install -y --no-install-recommends libatomic1 \
    && playwright install --with-deps --only-shell chromium \
    && chmod -R a+rX /ms-playwright \
    && rm -rf /var/lib/apt/lists/*
# 4. The service's code
COPY ${SERVICE_DIR}/ /app/

# 5. Never run as root inside the container
RUN useradd --create-home --uid 10001 appuser
USER appuser

# Take jobs from the "ingestion" queue in Redis. --concurrency = jobs at the same time.
CMD ["celery", "-A", "config", "worker", "-Q", "ingestion", "--concurrency", "2", "--loglevel", "INFO"]
