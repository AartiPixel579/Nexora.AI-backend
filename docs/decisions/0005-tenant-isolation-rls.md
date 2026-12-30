# 0005 – Tenant isolation with Row-Level Security (B09)

- **Date:** 2026-12-04
- **Status:** Accepted (Aarti, reviewed by Kiran)
- **Task:** B09

## Decision

Every client company (tenant) can only ever read or change its own rows. This is enforced by
**PostgreSQL Row-Level Security (RLS)**, so it holds even when the code forgets a filter.

1. Every tenant-owned table has a `tenant_id` column and a policy `tenant_isolation`:
   `tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid`, for reading (`USING`)
   **and** writing (`WITH CHECK`). RLS is **enabled and forced** (forced = it also applies to the
   table owner `nexora_app`).
2. The **tenant guard** (`platform_common.tenancy.db`, switched on by the Django app
   `platform_common.tenancy`) runs before every query and copies the current tenant
   (`platform_common.tenancy.context`) into Postgres with `set_config('app.tenant_id', …, true)`
   (= `SET LOCAL`, only for the current transaction).
3. **No tenant set → zero rows.** The database fails closed, never open.
4. Every web request is one transaction (`ATOMIC_REQUESTS = True`), so the setting holds for all
   queries of the request. Code outside requests (Celery tasks, scripts) uses
   `tenant_transaction(tenant_id)`.
5. A query made while a tenant is set but **outside** a transaction raises
   `TenantQueryOutsideTransaction` instead of silently returning nothing.
6. Services connect as `nexora_app` (not a superuser, `NOBYPASSRLS`) – see 0001.

## Tables (core-service)

| Table | RLS | Policy column |
|---|---|---|
| `tenants` | ✅ forced | `id` (a tenant sees only its own row) |
| `users` | ✅ forced | `tenant_id` |
| `user_directory` | ❌ **the one documented exception** | – |
| `company_directory` | ❌ same reason as `user_directory` (decision 0040): only the compared company name and the tenant id | – |
| `platform_staff`, `platform_staff_refresh_tokens` (proposed, decision 0042) | ❌ PixelVyne's own staff, not a client company's: no `tenant_id`, no client data | – |

**Why `user_directory` has no RLS:** at login (B10) only the email is known, not the tenant, and RLS
hides every user until the tenant is set. The directory maps `email → tenant_id, user_id`; login
looks up the tenant there, sets it, then loads the user **under RLS** and checks the password.
The directory holds **no password** and no personal data besides the email. It also makes email
addresses unique across the platform.

**Creating a tenant:** the tenants policy also checks writes, so the new tenant's ID is set as the
current tenant first: `with tenant_transaction(new_id): Tenant.objects.create(id=new_id, …)`.

## Rules for every new table

1. Tenant-owned → it has `tenant_id` and its migration ends with `*rls_operations("<table>")`.
2. Every service's tests should call `find_tables_without_rls()`; it fails for any table (or
   partition) in the service's schema that has a `tenant_id` column but is missing RLS enabled,
   RLS forced, or a policy on `app.tenant_id`. core-service already does.
3. **Partitions** (e.g. B16's `chunks_<tenant>`, see 0004): policies are not inherited, so each
   partition needs ENABLE + FORCE + the same policy. `find_tables_without_rls()` checks the
   tables of the schema it runs in, so the ingestion service's tests (B16) must call it too,
   after creating a test partition.
4. A table without `tenant_id` that still holds tenant data is not allowed without a new decision.

## Rules for code

- **Async views** cannot run inside `ATOMIC_REQUESTS` (Django refuses). Mark them
  `@transaction.non_atomic_requests` and do database work through `sync_to_async` inside
  `tenant_transaction(...)`. Relevant for streaming chat (B21). `/health/` and the docs pages are
  already non-atomic (they use no database).
- **Celery tasks**: always `with tenant_transaction(tenant_id): …` around database work.
- **Production (Supabase pooler):** `SET LOCAL` stays inside one transaction, so it is safe with
  transaction-mode connection pooling.

## Cost

One extra tiny statement (`set_config`) per query. Accepted for correctness; optimise only if
measurements show a problem.

## Consequences

- B10 login: directory lookup → set tenant → load user → check password.
- B11 API keys, B12 settings, B13 knowledge sources, B22 tickets, …: their tables use
  `rls_operations` from day one.
- Deleting a client account (future task) must also remove its `user_directory` entries.
