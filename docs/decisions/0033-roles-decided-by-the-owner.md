# 0033 - Roles decided by the owner

- **Status:** Proposed (Aarti, 2026-12-23; manager: "the owner decides which role has what
  permission"). To be agreed with Kiran before any code: it changes the token and the role
  checks of forms-service and chat-service (platform-common).
- **Date:** 2026-12-23
- **Applies to:** core-service, platform-common, chat-service, forms-service, dashboard;
  contracts `core.yaml`, `chat.yaml`, `forms.yaml`
- **Replaces:** the fixed roles of 0016 (owner, admin, knowledge_editor, agent, viewer)
- **Builds on:** 0005 (RLS), 0029 (tokens, `pwd_change`), 0031 (hidden features)

## Context
Today every company has the same five roles, and what each role may do is written in the code
(and in the contracts' `x-roles`). Clients want to decide this themselves: for example a
"Knowledge editor" who adds and deletes knowledge but cannot approve it, sees learned answers,
and never sees branding or API keys.

## Decision
1. **A role is a name plus a list of permissions, per company.** Table `roles` (tenant_id,
   Row-Level Security): name (1-50 characters, unique in the company), permissions, created
   and changed by/at. At most 20 roles per company. Every user has exactly one role.
2. **The Owner role is fixed:** every permission, plus the owner-only things that are not
   permissions (managing roles, managing owners, website reading limits). It cannot be
   renamed, changed or deleted. There is always at least one active owner (rule kept).
3. **Only owners manage roles:** create, rename, change permissions, delete. A role can be
   deleted only when nobody has it (409 otherwise). Every change is audited (`role.created`,
   `role.updated`, `role.deleted`) with the permissions before and after.
4. **The permissions** (the tick boxes; today's rules in brackets):

   | Permission | What it allows | Today |
   |---|---|---|
   | `knowledge.view` | See knowledge sources and their history | owner, admin, editor, viewer |
   | `knowledge.edit` | Add, rename, new version, delete; ask for changes | owner, admin, editor |
   | `knowledge.approve` | Approve or reject sources and requests, make live | owner, admin |
   | `learned_answers.review` | Review answers offered by agents | owner, admin, editor |
   | `conversations.view` | Chat history with the sources of each answer | owner, agent |
   | `tickets.view` | See handed-over chats (tickets) | owner, admin, agent, viewer |
   | `tickets.handle` | Assign, reply, resolve, reopen tickets | owner, admin, agent |
   | `analytics.view` | Analytics and plan usage | owner, admin, viewer |
   | `forms.view` | See form templates | everyone |
   | `forms.manage` | Create, change, archive form templates | owner, admin |
   | `branding.view` | See branding and chatbot settings | everyone |
   | `branding.edit` | Change branding and chatbot settings | owner, admin |
   | `api_keys.manage` | API keys | owner, admin |
   | `team.manage` | Add teammates, change their role, deactivate, reset passwords | owner, admin |
   | `audit.view` | The audit log | owner, admin |

   Hidden features (0031) also hide their permissions (`forms.*`, `learned_answers.review`).
   Giving a role a permission it cannot use without another one is refused (for example
   `knowledge.edit` or `knowledge.approve` without `knowledge.view`, `branding.edit` without
   `branding.view`, `tickets.handle` without `tickets.view`).
5. **Ready-made roles for a new company** (the owner can change or delete them):
   - **Admin:** every permission.
   - **Knowledge editor:** `knowledge.view`, `knowledge.edit`, `learned_answers.review`. No
     approval, no branding, no API keys (the manager's rule).
6. **Existing companies (migration):** their roles become rows with exactly today's
   permissions, so nobody gains or loses anything: Owner, Admin, Knowledge editor, and - only
   where someone has it today - Agent and Viewer. `users.role` becomes `users.role_id`.
7. **Checks:** every core endpoint asks for a permission instead of a list of roles
   (`HasPermission.of("knowledge.approve")`). The contracts replace `x-roles` with
   `x-permission`, and the role tests become permission tests.
8. **Other services:** the access token carries `role` (the role's id and name) and `perms`
   (the permission list) instead of a fixed role name. platform-common checks `perms`
   (`HasPermission`), for forms-service and chat-service. A permission change reaches them at
   the next token refresh (at most 15 minutes); core itself reads the database at once.
9. **API** (`core.yaml`): `GET /v1/roles`, `POST /v1/roles`, `PATCH /v1/roles/{id}`,
   `DELETE /v1/roles/{id}`, `GET /v1/permissions` (the list with labels for the tick boxes).
   `User.role` and `Me.role` become `{id, name, is_owner}`; `Me` gets `permissions`.
   Teammates are given a role by `role_id`.
10. **Dashboard:** Settings > Roles (owner only) with a table of tick boxes per role; the Team
    page picks a role from the company's list; every page, link and button asks a permission
    (today's `can(...)` stays, it reads `Me.permissions`).

## Order of work (one PR each)
1. This decision + the contracts (`core.yaml`, `chat.yaml`, `forms.yaml`) - review by Kiran.
2. platform-common: `perms` in the token, `HasPermission` (Kiran or Aarti, review by the other).
3. core: `roles` table, migration, endpoints, permission checks, token claims.
4. chat-service and forms-service: `HasPermission` (Kiran).
5. dashboard: Roles page, Team role picker, permissions from `Me`.
Until step 3 is deployed, nothing changes for users.

## Open points (to confirm in review)
- Can an owner make more owners (today yes, by giving the Owner role)? Proposed: yes.
- Should admins also manage roles? Proposed: no, owners only (manager's words).
- 0031's `agent_role` / `viewer_role` switches are dropped once this is in (there are no
  fixed roles any more); `human_handoff` stays.
