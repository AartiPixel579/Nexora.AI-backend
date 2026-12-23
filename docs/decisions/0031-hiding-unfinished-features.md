# 0031 - Hiding unfinished features (demo)

- **Status:** Accepted (Aarti, with the manager, 2026-12-23)
- **Date:** 2026-12-23
- **Applies to:** core-service, dashboard; contract `core.yaml` (`Me.hidden_features`)
- **Builds on:** B12 (tenant settings, `enabled_features`), B25 (learned answers), 0030

## Context
The product is shown to clients. Forms, learned answers, human handoff and the agent and
viewer roles are not finished or not tested end to end, so they must not appear in the demo,
but the code must stay (it is merged and work on it continues).

## Decision
1. **One setting on core: `HIDDEN_FEATURES`** (comma list: `forms`, `learned_answers`,
   `human_handoff`, `agent_role`, `viewer_role`). Empty = everything shown (default, tests,
   laptops). An unknown name stops core at start-up, so a typo is never silently ignored.
   For every company at once; per-company switches stay in `enabled_features`.
2. **core enforces it**, so a hidden feature cannot be reached by calling the API directly:
   - `learned_answers`: every `/v1/knowledge-candidates` endpoint answers 404 for every role;
     the bell has no learned-answer items.
   - `forms`, `learned_answers`, `human_handoff`: the tenant settings (dashboard, chat-service,
     widget) show `enabled_features.forms` / `learning` / `human_handoff` as false. The
     company's saved choice is kept and comes back when the feature is shown again.
   - `agent_role`, `viewer_role`: that role cannot be given when adding a teammate or changing
     a role (400 on `role`, "This role is not available yet."). People who already have it
     keep it (the demo companies are new).
3. **The dashboard reads the list from `GET /v1/auth/me` (`hidden_features`)** - one place to
   configure, nothing on Vercel. A hidden feature removes the permission behind its pages,
   links and buttons (Forms, Learned answers), and hidden roles are not offered on Team.
4. **Human handoff** is hidden together with the agent role (agents are the people who answer
   handed-over chats). The owner still sees Conversations.
5. **Demo (Railway core):** `HIDDEN_FEATURES=forms,learned_answers,human_handoff,agent_role,viewer_role`.

## Consequences
- No change in forms-service, chat-service or platform-common. forms-service's endpoints still
  answer if called directly with a dashboard login; they are only reached from the dashboard,
  which hides them. chat-service follows `enabled_features` from core, as before.
- Decision 0032 (roles decided by the owner) will replace the fixed agent and viewer roles;
  `agent_role` and `viewer_role` will then be dropped from the list.
