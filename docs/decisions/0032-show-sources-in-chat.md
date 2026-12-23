# 0032 - Showing the sources of answers in the chat: the owner decides

- **Status:** Proposed (Kiran, 2026-12-23); Accepted when Aarti approves this PR
- **Date:** 2026-12-23
- **Applies to:** core-service (tenant settings), chat-service, dashboard (Branding), widget
- **Builds on:** 0011 (tenant settings), 0020 (retrieval), 0025 (website files and links)
- **Changes:** the rule of chat.yaml (#114) that visitors never get sources

## Context
Every answer is saved with its sources (title, address, page, knowledge source). Since #114
only owners and agents see them, in the dashboard history; the widget and secret API keys
always got `sources: []`. Some companies want visitors to see where an answer comes from
(trust, "read more"); others do not want their documents named. It should be the owner's
choice.

## Decision
1. **A tenant setting `show_sources`** (true/false), **off by default**: nothing changes for
   existing companies. Part of the settings versions like every other setting.
2. **Only the owner changes it** (like `crawl`, 0025): an admin's settings change that
   contains `show_sources` is refused with `403 permission_denied` and nothing is saved;
   without it, admins change settings as before. Who may make an older settings version
   live again with a different `show_sources` follows the rule for `crawl` (0011 update: to
   be decided).
3. **Who gets the sources of an answer:**

   | Caller | Sources |
   |---|---|
   | Widget (publishable key) | only when `show_sources` is on |
   | Company's server (secret key) | always (the company's own system, not a visitor) |
   | Dashboard history (owner, agent) | always (as since #114) |
   | Dashboard (other roles) | no access to the history (as since #114) |

   When it is off, visitors get `sources: []` - not even hidden in the network data.
4. **What a source shows** (unchanged data): title; for website pages and website files the
   address (PDFs with `#page=N`); for uploaded documents the page number and **no address**
   (their files are private).
5. **The widget** shows the sources of an answer under it when it gets any: title, page and a
   link for http(s) addresses (new tab, `noopener noreferrer`), the same link rules as answers
   (0025). The stream (not built yet) will follow the same rule.
6. A change takes effect at once for new answers (settings reach chat through core's settings
   cache, at most a few minutes); answers already given keep what they were sent with.

## Consequences
- Contracts: `core.yaml` (TenantSettings and its update get `show_sources`), `chat.yaml`
  (the sources rules of the message list, send and Message.sources), role table in
  `docs/openapi/README.md`.
- core: the setting with its owner-only check; chat: the rule in point 3 (it already gets the
  settings from core); dashboard: an owner-only switch in Branding; widget: the source line.
- `docs/manual-tests.md`: a check for both positions of the switch.
