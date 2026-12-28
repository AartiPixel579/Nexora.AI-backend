# 0039: The chat's picture: the Nexora.ai mascot or the uploaded logo

- **Status:** Accepted (Aarti, 2026-12-28). Kiran reviews the widget config change.
- **Why:** The redesign mockup lets a company choose the Nexora.ai mascot or its own
  picture. Aarti: someone who goes back to the mascot must not lose the uploaded logo,
  so changing their mind needs no new upload.

## Decision

1. A new setting, `avatar`, is `"mascot"` or `"logo"`. It is versioned like the other
   settings, and owners and admins change it (branding).
2. Choosing the mascot keeps the saved logo. `TenantSettings.logo_url` still returns it, so
   the dashboard can show it and switch back without a new upload.
3. `"logo"` needs a logo. Asking for it without one gets a `400` on `avatar`. Removing the
   logo switches back to the mascot. Uploading a new logo without sending `avatar`
   chooses `"logo"`.
4. New companies start with the mascot. Versions saved before this decision have no value:
   they read as `"logo"` if they had a logo, otherwise `"mascot"`. Nothing changes for
   companies that already have a logo.
5. `GET /v1/widget/config` returns `avatar` too, and `logo_url: null` while the mascot is
   chosen. The widget shows the mascot when there is no logo.
