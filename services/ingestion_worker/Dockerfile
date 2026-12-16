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
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    DOCLING_ARTIFACTS_PATH=/opt/docling-models

ARG SERVICE_DIR
ARG INSTALL_DEV=false
# OCR languages whose models are downloaded (same value as EXTRACTION_OCR_LANGUAGES)
ARG OCR_LANGUAGES=en,hi

WORKDIR /app

# 1. Shared package (tenant context, request IDs, service tokens)
COPY packages/platform_common /tmp/platform_common
RUN pip install /tmp/platform_common && rm -rf /tmp/platform_common

# 2a. PyTorch CPU-only, for Docling (B15). Installed before the other libraries so pip does
#     not pull the default build, which adds about 2 GB of GPU (CUDA) libraries.
RUN pip install --index-url https://download.pytorch.org/whl/cpu torch torchvision

# 2b. The service's libraries (copied before the code, so Docker can reuse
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
# 3b. Docling's models (page layout, tables, OCR for OCR_LANGUAGES), downloaded now so jobs
#     never download anything. About 500 MB.
RUN set -e; langs=""; \
    for code in $(echo "$OCR_LANGUAGES" | tr ',' ' '); do langs="$langs --easyocr-lang $code"; done; \
    docling-tools models download layout tableformer easyocr $langs -o /opt/docling-models; \
    chmod -R a+rX /opt/docling-models

# 4. The service's code
COPY ${SERVICE_DIR}/ /app/

# 5. Never run as root inside the container
RUN useradd --create-home --uid 10001 appuser
USER appuser

# Take jobs from the queues of docs/contracts/celery-tasks.md: "ingestion-priority" (a
# tenant's first uploads, decision 0015), "ingestion", and "ingestion-rich" (pass 2, the rich
# engine; sent by this worker itself). Celery takes the queues in this order.
# --concurrency = jobs at the same time; one job at a time on a laptop (8 GB). Production
# runs separate workers (0015, point 6) by overriding this command, e.g.
#   celery -A config worker -Q ingestion-priority ...   (first uploads)
#   celery -A config worker -Q ingestion ...            (everything else)
#   celery -A config worker -Q ingestion-rich ...       (rich pass, several in parallel)
CMD ["celery", "-A", "config", "worker", "-Q", "ingestion-priority,ingestion,ingestion-rich", "--concurrency", "1", "--loglevel", "INFO"]
