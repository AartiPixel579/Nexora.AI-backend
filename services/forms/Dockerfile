# =====================================================================
# Nexora.AI - Django service image (B03 template)
#
# The same Dockerfile works for every service. Build context = repo root,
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
    PORT=8000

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

# 3. The service's code
COPY ${SERVICE_DIR}/ /app/

# 4. Never run as root inside the container
RUN useradd --create-home --uid 10001 appuser
USER appuser

EXPOSE 8000

# Uvicorn = ASGI server, so async views work. Port comes from $PORT.
# --no-access-log: our own access log (config/access_log.py) includes the request ID.
# --lifespan off: Django does not use ASGI startup/shutdown events.
CMD ["sh", "-c", "exec uvicorn config.asgi:application --host 0.0.0.0 --port ${PORT} --no-access-log --lifespan off"]