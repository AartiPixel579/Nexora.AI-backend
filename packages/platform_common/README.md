# platform-common

Shared Python package for all Nexora.AI services (task B04).
Decisions and reasons: [docs/decisions/0002-platform-common.md](../../docs/decisions/0002-platform-common.md).

| Module | What it does |
|---|---|
| `platform_common.tenancy.context` | The current tenant (UUID) for this request |
| `platform_common.tenancy.service_token` | Short-lived tokens for service-to-service calls |
| `platform_common.request_id` | The current request ID |
| `platform_common.middleware` | Sets / clears request ID and tenant for every request |
| `platform_common.headers` | Header names + headers for calling another service |
| `platform_common.log_context` | Adds `request_id` and `tenant_id` to every log line |
| `platform_common.errors` | The error format of every API (B06) |
| `platform_common.pagination` | `{items, page, page_size, total}` for list endpoints (B06) |
| `platform_common.tenancy.db` | Row-Level Security: tenant guard, `tenant_transaction`, `rls_operations`, `find_tables_without_rls` (B09) |

## Install in a service
In the service's Dockerfile (build context = repo root):
```dockerfile
COPY packages/platform_common /tmp/platform_common
RUN pip install /tmp/platform_common
```

## Settings (in the service's Django settings, values from `.env`)
```python
import os

SERVICE_NAME = os.environ["SERVICE_NAME"]                  # e.g. "chat-service"
SERVICE_TOKEN_SECRET = os.environ["SERVICE_TOKEN_SECRET"]  # min 32 characters

MIDDLEWARE = [
    "platform_common.middleware.RequestContextMiddleware",  # near the top
    # ... Django's middleware ...
]

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "filters": {
        "request_context": {"()": "platform_common.log_context.RequestContextLogFilter"},
    },
    "formatters": {
        "standard": {
            "format": "%(asctime)s %(levelname)s %(name)s "
                      "request_id=%(request_id)s tenant_id=%(tenant_id)s %(message)s",
        },
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "standard",
            "filters": ["request_context"],
        },
    },
    "root": {"handlers": ["console"], "level": os.environ.get("LOG_LEVEL", "INFO")},
}
```

## Use it
**Set the tenant after authentication** (B10 / B11):
```python
from platform_common.tenancy.context import set_current_tenant
set_current_tenant(api_key.tenant_id)
```

**Read the tenant** (B09 database helper, queries, Celery):
```python
from platform_common.tenancy.context import get_current_tenant, require_current_tenant, tenant_context

tenant_id = require_current_tenant()   # raises if no tenant is set

with tenant_context(tenant_id):        # e.g. inside a Celery task
    ...
```

**An internal endpoint** (only our own services may call it):
```python
from rest_framework.permissions import IsAuthenticated
from rest_framework.views import APIView
from platform_common.tenancy.service_token import ServiceTokenAuthentication

class TenantSettingsInternalView(APIView):
    authentication_classes = [ServiceTokenAuthentication]
    permission_classes = [IsAuthenticated]
    # request.user.service = calling service; get_current_tenant() = tenant from the token
```

**Call another service:**
```python
from platform_common.headers import internal_headers
headers = internal_headers("core-service")   # X-Service-Token (+ current tenant) and X-Request-ID
# send `headers` with the service's HTTP client
```

**Streaming responses** (B21): the body is produced after the middleware has cleared
the context, so capture the tenant in the view and wrap the generator:
```python
tenant_id = require_current_tenant()

def stream():
    with tenant_context(tenant_id):
        yield ...
```

**Errors** (B06): every error looks like
`{"error": {"code", "message", "details", "request_id"}}` (docs/openapi/README.md).
In the service's settings and `config/urls.py`:
```python
REST_FRAMEWORK = {"EXCEPTION_HANDLER": "platform_common.errors.exception_handler", ...}
handler404 = "platform_common.errors.page_not_found"
handler500 = "platform_common.errors.server_error"
```
In views, raise DRF's exceptions (`ValidationError`, `NotFound`, `PermissionDenied`, ...)
or the extra ones:
```python
from platform_common.errors import Conflict, PersonalDataDetected, QuotaExceeded, ServiceUnavailable

raise Conflict("Only pending sources can be approved.")
raise QuotaExceeded(details={"limit": 1000})
```
Any other exception becomes `500 internal_error`: the details go to the log only.
`ERROR_CODES` must match the contract's `ErrorBody.code` (checked by every service's tests).

**Pagination** (B06): every list endpoint returns `{items, page, page_size, total}`.
```python
from platform_common.pagination import PagePagination

class UserListView(ListAPIView):
    pagination_class = PagePagination
```
`?page=` from 1 (a page after the last one gives empty `items`), `?page_size=` 1-100 (default 20);
any other value is `400 validation_error`.

## Run the tests
From the repo root (Docker Desktop running):
```powershell
docker run --rm -v "${PWD}/packages/platform_common:/pkg" -w /pkg python:3.12-slim sh -c "pip install -q --root-user-action=ignore '.[test]' && pytest -v"
```
