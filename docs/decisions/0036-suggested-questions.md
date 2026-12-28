# 0036 - Suggested questions under the welcome message

- **Status:** Proposed (Aarti, 2026-12-28). Accepted when Kiran approves this PR.
- **Date:** 2026-12-28
- **Applies to:** core-service (tenant settings), dashboard (Branding), widget; contract
  `core.yaml`
- **Builds on:** B12 (settings versions), 0030 (languages)

## Context
The manager's BRD (Branding > Greeting) and mockup: "Welcome message + up to 3 suggested
questions, shown under the welcome". Visitors tap one instead of typing, which shows what the
assistant can answer.

## Decision
1. **New setting `suggested_questions`**: a list of up to **3** texts, each **1-100**
   characters after trimming, no two the same (ignoring case). `[]` = none (the default).
2. **Saved like every other branding field:** `PATCH /v1/tenant/settings` replaces the whole
   list and makes a new settings version (owner, admin; same `expected_version` rule). Old
   versions keep theirs; versions from before this field show `[]`. Making an older version
   live brings its questions back.
3. **Shown to visitors:** `GET /v1/widget/config` (and the internal settings for chat-service)
   includes the list. The widget shows each as a chip under the welcome message; tapping one
   sends it as the visitor's first message. Chips disappear once the conversation has started.
4. **Language:** the owner writes them in one language (usually English), like the welcome
   message. They are not translated in this version.

## Consequences
- Contract: `TenantSettings`, `UpdateTenantSettingsRequest`, `WidgetConfig` get
  `suggested_questions`.
- core: no migration (the settings snapshot is JSON); `in_range()` returns `[]` for older
  versions and never more than 3.
- Dashboard Branding > Greeting: "Suggested questions (up to 3)" with add / remove; widget:
  the chips.
