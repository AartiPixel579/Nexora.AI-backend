# 0042: The PixelVyne console – staff accounts, clients, credentials by email

- **Status:** Proposed (Aarti, 2026-12-30). **Kiran reviews before any code** (new tables
  without RLS, reads across companies, a second kind of login).
- **Asked by:** Aarti / Kanika: "pixelvyne should have one dashboard with info about which
  company client purchase our services which plans and analyse all necessary and when they
  purchase we provide them credentials via email and all then they get and login as owner".

## Context

Today a company gets an account only through the public sign-up (`POST /v1/auth/register`),
and plans are changed with `python manage.py set_plan`. PixelVyne staff have no screen to see
their clients, add one, change a plan or suspend a company. Payment is **out of scope**: this
shows the flow; staff add a paying client by hand.

Aarti's answers (2026-12-29):
- its **own app and address** (`apps/platform`, e.g. `console.nexora.ai`), not a page of the
  client dashboard;
- a **separate login for PixelVyne staff**, created by a command (no sign-up);
- **public sign-up stays**;
- per client: add, change plan, suspend / reactivate, resend the login email; an overview of
  usage per client and in total.

## Decision

### 1. Staff accounts (core, new table `platform_staff`)
- `platform_staff(id, email unique, name, password hash, is_active, last_login_at,
  created_at, updated_at)`. **Not tenant-owned → no `tenant_id`, no RLS** (added to the
  0005 table as the third documented exception, with this reason: staff belong to PixelVyne,
  not to a client company). It holds no client data.
- Created only by a command: `python manage.py create_staff <email> "<name>"` asks for the
  password twice (never on the command line, never in logs). `deactivate_staff <email>` stops
  a login. No staff sign-up, no staff "forgot password" for now (a new password = the command
  again with `--reset`).
- Same password rules as dashboard users (`accounts/password_rules.py`).

### 2. Staff login is a separate kind of token
- `POST /v1/platform/auth/login`, `POST /v1/platform/auth/refresh`, `POST
  /v1/platform/auth/logout`, `GET /v1/platform/auth/me`.
- Tokens are signed like the dashboard's, with **`typ` = `staff_access` / `staff_refresh`**,
  `sub` = staff id and **no `tenant_id`**. A new `StaffJWTAuthentication` accepts only these;
  the dashboard's `JWTAuthentication` rejects them (it requires `typ=access` and a
  `tenant_id`), and staff endpoints reject dashboard tokens. Staff are never a `User` and get
  no dashboard permissions. Refresh tokens are stored and rotated like the dashboard's
  (`platform_staff_refresh_tokens`, no RLS, same reason).
- Login attempts are limited per email and IP, with the same cache counter as
  forgot-password (the dashboard login has none yet). Every staff action is audited
  (`actor_type=staff`).

### 3. Reading across companies without switching RLS off
- **No `BYPASSRLS` role, no policy change.** The list of companies comes from
  `user_directory` (no RLS, already the source for `remove_deleted_sources`); for each
  company the console opens `tenant_transaction(tenant_id)` and reads that company's rows
  **under its own RLS**, exactly like the existing commands.
- This is one small transaction per company: fine for tens to a few hundred clients. If the
  list grows past that, a daily summary table is the next step (not now).

### 4. Client endpoints (staff only, all under `/v1/platform/`)
| Method | Path | What |
|---|---|---|
| GET | `clients` | every company: name, plan, status, owner (name, email), created, last login of anyone, messages this month vs. the plan's limit, knowledge sources, conversations this month (distinct conversations in core's usage
  events; core cannot read chat's tables). Search by name/email, filter by plan/status. |
| GET | `clients/{tenant_id}` | the same plus: users per role, last 6 months of messages, how it was added (sign-up / console) |
| POST | `clients` | **Add client**: company name, owner name, owner email, plan. Creates the company exactly like sign-up (same `company_directory` check, settings v1, "General" query type), the owner with `must_change_password = true`, and sends the login email. |
| PATCH | `clients/{tenant_id}` | `plan` (one of `USAGE_PLANS`) and/or `status` (`active` / `suspended`) |
| POST | `clients/{tenant_id}/resend-login` | a new login email to the owner (the old link stops working) |
| GET | `overview` | totals: clients by plan and status, messages this month, new clients this month |

- **Suspend** reuses what already exists: a suspended company cannot log in, its tokens stop
  working and its API keys (the widget) are refused (`is_allowed_to_log_in`,
  `api_keys/authentication.py`). The console only flips `tenants.status`. Its data stays.
- Plan and status changes write the same audit events as `set_plan`, with the staff member
  as actor.

### 5. The login email: a link, not a password
- Proposed: the email has the dashboard address, the owner's email and a **"Set your
  password" link** (Django's password-reset token, the same as forgot-password, valid
  **72 hours** for this email: `CLIENT_WELCOME_LINK_HOURS`). No password is ever written in
  an email. Until the owner sets one, the account has an unusable password.
- "Resend login email" makes a new link; the old one stops working once a password is set.
- Sent after commit, a mail problem is logged and shown to the staff member as "the email
  could not be sent – resend it" (the client is still created), using the existing Gmail SMTP
  settings (`EMAIL_HOST`…). Text in English for now.
- `must_change_password` stays for owners/admins who give a teammate a password (unchanged).

### 6. The app (`apps/platform`, frontend repo)
- Next.js like the dashboard, its own Vercel project and address, its own login page. Pages:
  Overview, Clients (table + search + filters), Client detail (plan, suspend/reactivate,
  resend email), Add client. Same UI parts as the dashboard (`packages/ui` if shared, else
  copied small pieces).
- Core needs the console's address for CORS/CSRF (`PLATFORM_APP_URL`, `.env.example`).

### 7. Out of scope now
Payments and invoices, plan prices, staff roles (every staff member can do everything),
staff forgot-password, impersonating a client, deleting a company.

## Consequences
- Two new tables without RLS (`platform_staff`, `platform_staff_refresh_tokens`): neither has
  client data; `test_tenant_isolation` lists them as exempt with this decision as the reason.
- The contract gets a `Platform` tag; `test_roles` treats `/v1/platform/*` as staff-only.
- New settings: `PLATFORM_APP_URL`, `CLIENT_WELCOME_LINK_HOURS` (72).

## Order of work (each its own PR, after Kiran's OK on this note)
1. Backend: staff table + commands + staff login (with tests).
2. Backend: client endpoints + login email + audit (with tests, contract).
3. Frontend: `apps/platform` (login, overview, clients, client detail, add client).
4. Railway/Vercel: the new Vercel project, `PLATFORM_APP_URL`, `create_staff` on Railway.

## Open points for Kiran
1. Staff tokens signed with the same key as dashboard tokens (different `typ`, no tenant), or
   a separate `STAFF_JWT_SECRET`? Proposed: separate secret, so a leak of one never signs the
   other.
2. The login email as a set-password link (proposed) instead of a temporary password.
3. Per-company reads in a loop (section 3) – OK for now?
