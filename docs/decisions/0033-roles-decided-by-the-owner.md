# 0033 - Roles decided by the owner

- **Status:** Accepted with the update below (Aarti, 2026-12-28; manager: "the owner decides
  which role has what permission"). Kiran reviews the PR (token, platform-common, chat).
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

## Update 2026-12-28: what was built (replaces points 4-10 where they differ)
Built in one backend PR so that **nothing changes for anyone until an owner edits a role**:
every check that used a list of roles now asks for a permission, and each ready-made role's
default permissions are exactly that old list (the old role tests pass unchanged).

- **Data:** table `roles` (RLS): a ready-made role the owner changed (`builtin` = admin,
  knowledge_editor, agent; saved only once changed) or a role the owner created. Users keep
  `users.role`; a created role is `role = "custom"` + `users.custom_role` (migration
  `accounts/0007_custom_role`, `roles/0001`, `roles/0002_rls`). No data migration: companies
  start on the defaults. Viewer stays only for old accounts (not editable, decision 0011).
- **Permissions** (`roles/catalogue.py`, `GET /v1/permissions`): knowledge.view / edit /
  approve; learned_answers.review / approve (0013 update, 0037); conversations.view;
  handoff.view / reply / all / manage / specialist and query_types.manage (0035);
  analytics.view; branding.view / edit; api_keys.manage; team.manage; audit.view. Each lists
  what it needs; saving a role without it is `400`. Owner-only, not permissions: managing
  roles and owners, website reading and sources in the chat.
- **Defaults** (= before 0033): Admin everything except conversations.view and
  handoff.specialist; Knowledge editor knowledge.view, knowledge.edit,
  learned_answers.review; Handoff specialist conversations.view, handoff.view, handoff.reply,
  handoff.specialist, branding.view; Viewer (old accounts) knowledge.view, handoff.view,
  handoff.all, analytics.view.
- **API:** `GET /v1/roles` (owner; and team.manage, to give roles), `POST /v1/roles`,
  `PATCH /v1/roles/{key}` (ready-made roles keep their name), `DELETE /v1/roles/{key}`
  (created role: only when nobody has it; ready-made role: back to its defaults). Owner role
  fixed (`409`). At most 20 created roles. Audited: `role.created`, `role.updated` (before
  and after), `role.reset`, `role.deleted`. Users get a created role with `role_id`; nobody
  but an owner can give a role with rights they do not have (`403`). `Me` and `User` gain
  `custom_role`; `Me` gains `permissions`.
- **Hidden features:** their permissions are not listed and are kept as they were when a role
  is saved; their endpoints keep their own `FeatureShown` checks.
- **Token:** `perms` (sorted list) next to `role`; platform-common accepts `role: custom`,
  reads `perms` (`DashboardUser.permissions`, `can()`); tokens without `perms` fall back to
  the old roles. chat-service: conversations need `conversations.view`. A change reaches chat
  at the next token refresh (at most 15 minutes); core reads the database at once.
- **Contracts:** `x-roles` now means "who has it by default"; the permission per endpoint is
  listed in `roles/catalogue.py` and the checks in each view.
- **Dashboard:** Roles and permissions page (owner), Team gives created roles, every page and
  button follows `Me.permissions` (frontend decision 0016).

## Update 2026-12-29: specialists by permission; Admins answer handed-over chats

Found in testing: an Admin given "Answer handed-over chats" could not be chosen in a query
type, because the dashboard's picker still used the old fixed list (Owner, Handoff
specialist).

1. **Who can be a specialist** is decided only by the permission `handoff.specialist`.
   `GET /v1/query-types/specialist-choices` (query_types.manage) lists the active teammates
   whose role has it, with the role's shown name. The dashboard picker uses it.
2. **Defaults (Aarti):** Owner, **Admin** and Handoff specialist answer handed-over chats.
   Admin now has `handoff.specialist` by default, so the Available switch and the specialist
   picker include Admins. Knowledge editor stays knowledge-only. The owner can untick it for
   any role, or tick it for another one, in Roles and permissions.
3. **Reading the chat.** Someone with `handoff.view` (the Handoff inbox) can read the
   messages of a conversation that was handed over: a ticket is open for it, or core's
   handoff events wrote into it. They cannot open other conversations or the conversation
   list, so an Admin specialist still does not read every chat (`conversations.view`
   unchanged). This is checked in chat-service.
4. **Contract changes:**
   - heartbeat and availability `x-roles` add admin.
   - New `SpecialistChoice` schema.
   - Kiran reviews (chat and contract).
