# Postman collections

Generated from the OpenAPI contracts in [`../openapi/`](../openapi/), so the whole backend can
be tested without a frontend.

| File | What |
|---|---|
| `core.postman_collection.json` | core-service (base URL `http://localhost:8001`) |
| `chat.postman_collection.json` | chat-service (`http://localhost:8002`) |
| `voice.postman_collection.json` | voice-service (`http://localhost:8003`) |
| `forms.postman_collection.json` | forms-service (`http://localhost:8004`) |
| `nexora-local.postman_environment.json` | Environment "Nexora local": login variables (empty) |
| `fix_postman_auth.py` | Tidies the exported collections (see "Regenerate") |

Requests are grouped in folders by tag (Auth, Users, Tickets, ...). Each request also has
example responses from the contract. Endpoints that are not built yet answer `404`.

## Use
1. Postman → **Import** → select the 4 collection files and the environment file.
2. Top right: choose the environment **Nexora local**.
3. Fill in the variables you need (**Environments → Nexora local**; never commit real values):

| Variable | Used by | How to get it |
|---|---|---|
| `bearerToken` | Dashboard endpoints | `POST /v1/auth/login` (core) → copy `access` |
| `secretApiKey` | Server-to-server calls (`X-API-Key`) | `POST /v1/api-keys` with `type: secret` → copy `key` (shown once) |
| `publishableKey` | Widget calls (`X-Publishable-Key`) | `POST /v1/api-keys` with `type: publishable` and `allowed_domains: ["localhost"]` |
| `conversationToken` | Widget calls for one conversation | `POST /v1/chat/conversations` → copy `conversation_token` |
| `serviceToken` | `/internal/v1/...` endpoints | Create one in a running service (see below); valid at most 5 minutes |
| `origin` | Widget calls | Default `http://localhost:3000`; its host must be in the publishable key's `allowed_domains` |

Each collection has its own `baseUrl` variable (the service's local port).

Tip: to test chat, voice and forms quickly from Postman, use the **secret key**: switch the
request's Authorization to *API Key*, key `X-API-Key`, value `{{secretApiKey}}` (no
conversation token or Origin needed).

### Creating a service token for testing
```powershell
docker compose exec <service> python manage.py shell -c "from platform_common.tenancy.service_token import create_service_token; print(create_service_token('core-service', tenant_id='<tenant uuid>', lifetime_seconds=300))"
```
Replace `<service>` with the calling service's compose name and `core-service` with the target
service (`chat-service`, `voice-service`, `forms-service`).

## Regenerate (after a contract change)
1. Postman: delete the 4 old collections, then **Import** the 4 YAML files from
   `docs/openapi/` with **View Import Settings → Folder organization: Tags**.
2. For each collection: **⋯ → More → Export collection → Other → Start Export →
   Export Collection**, saved into this folder as `<service>.postman_collection.json`.
3. Run (Docker Desktop running, from the repo root):
   ```powershell
   docker run --rm -v "${PWD}/docs/postman:/postman" -w /postman python:3.12-slim python fix_postman_auth.py
   ```
   Every line must end with `0 leftover {{apiKey}}`.
4. Commit the changed files together with the YAML change.
