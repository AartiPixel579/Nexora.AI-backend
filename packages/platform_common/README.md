# platform-common

Shared Python package for all Nexora.AI services (task B04).
Decisions and reasons: [docs/decisions/0002-platform-common.md](../../docs/decisions/0002-platform-common.md).

| Module | What it does |
|---|---|
| `platform_common.tenancy.context` | The current tenant (UUID) for this request |
| `platform_common.tenancy.service_token` | Short-lived tokens for service-to-service calls |
| `platform_common.user_token` | Checks dashboard login tokens (from core) in every service; `HasRole` (decision 0023) |
| `platform_common.request_id` | The current request ID |
| `platform_common.middleware` | Sets / clears request ID and tenant for every request |
| `platform_common.headers` | Header names + headers for calling another service |
| `platform_common.log_context` | Adds `request_id` and `tenant_id` to every log line |
| `platform_common.errors` | The error format of every API (B06) |
| `platform_common.pagination` | `{items, page, page_size, total}` for list endpoints (B06) |
| `platform_common.tenancy.db` | Row-Level Security: tenant guard, `tenant_transaction`, `rls_operations`, `find_tables_without_rls` (B09) |
| `platform_common.audit` | Sends audit events to core's audit log, after the commit, with retries |
| `platform_common.privacy` | Privacy layers 1-3: keep only needed fields, find and mask personal data (B17) |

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
JWT_SECRET_KEY = os.environ["JWT_SECRET_KEY"]  # only if the service checks dashboard logins
CORE_SERVICE_URL = os.environ.get("CORE_SERVICE_URL", "http://core:8001")  # audit events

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

**Audit events** (decision 0014): who did what, recorded in core's audit log.
```python
from platform_common import audit

audit.record_after_commit(
    tenant_id,
    audit.event(
        "form_template.archived",          # <resource>.<verb>
        actor=audit.user(request.user.id),  # or audit.api_key(...), audit.service()
        target=("form_template", template.id),
        metadata={"version": template.version},  # small facts only, never customer data
    ),
)
```
Sent only after the database commit (never for a rolled-back change), with a service
token. Core down or busy: 3 more tries (0.5 s, 1 s, 2 s), then the event is logged as lost
(action and target only). For events that must never be lost (vault reveals, 0024), use
an outbox table in the service instead.

## Run the tests
From the repo root (Docker Desktop running). Includes the privacy extra (B17); the
`nexora-pip-cache` volume keeps the ~600 MB download, so only the first run is slow:
```powershell
docker run --rm -v "${PWD}/packages/platform_common:/pkg" -v nexora-pip-cache:/root/.cache/pip -w /pkg python:3.12-slim sh -c "pip install -q --root-user-action=ignore '.[test,privacy]' && pytest -v"
```

## Privacy layers 1-3 (B17)
Details and reasons: [docs/decisions/0009-privacy-layers.md](../../docs/decisions/0009-privacy-layers.md).

Layers 2-3 need the `privacy` extra (Presidio, spaCy and its ~560 MB English model), so
only services that check text install it. In their Dockerfile:
```dockerfile
COPY packages/platform_common /tmp/platform_common
RUN pip install "/tmp/platform_common[privacy]"
```

```python
from platform_common.privacy import keep_only, protect, warm_up

# Layer 1: keep only the fields this form needs (works without the extra)
minimal = keep_only(submitted, ["name", "email"])   # .data, .dropped (names only)

# Layers 2 + 3: before saving a message or sending it to the AI model
safe = protect("Hi, I am Ravi Kumar, call me on 98765 43210")
safe.text                    # "Hi, I am <PERSON_1>, call me on <PHONE_NUMBER_1>"
safe.contains_personal_data  # True
safe.personal_data_types     # ["PERSON", "PHONE_NUMBER"]
safe.tokens                  # {"<PERSON_1>": "Ravi Kumar", ...} -> token vault (B27), never log

# Other actions per type: "token" (default), "mask" (XXXX XXXX 5246) or "remove"
protect(text, actions={"IN_AADHAAR": "mask", "CREDIT_CARD": "remove"})

# Call once when the service starts (loading spaCy takes a few seconds)
warm_up()
```
Types: `PERSON`, `EMAIL_ADDRESS`, `PHONE_NUMBER`, `CREDIT_CARD`, `IBAN_CODE`, `IP_ADDRESS`,
`IN_AADHAAR`, `IN_PAN`, `IN_BANK_ACCOUNT`, `IN_IFSC`, `IN_UPI_ID`.
