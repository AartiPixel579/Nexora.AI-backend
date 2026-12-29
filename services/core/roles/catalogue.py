"""The permissions an owner can tick per role (decision 0033, updated 2026-12-28).

Every role check in core asks for one of these (accounts.permissions.HasPermission). The
defaults are exactly the fixed role lists from before 0033, so nothing changes for anyone
until an owner edits a role. The owner always has every permission, plus owner-only things
that are not permissions (managing roles and owners, website reading, sources in the chat).
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Permission:
    key: str
    group: str
    label: str
    # Other permissions this one cannot work without (ticked together)
    needs: tuple[str, ...] = ()
    # Hidden together with this feature (decision 0031)
    feature: str | None = None


PERMISSIONS: tuple[Permission, ...] = (
    Permission("knowledge.view", "Knowledge", "See knowledge sources and their history"),
    Permission(
        "knowledge.edit",
        "Knowledge",
        "Add, rename, delete and update sources; ask for changes",
        ("knowledge.view",),
    ),
    Permission(
        "knowledge.approve",
        "Knowledge",
        "Approve or reject sources and requests; make a version live",
        ("knowledge.view",),
    ),
    Permission(
        "learned_answers.review",
        "Learned answers",
        "See and edit learned answers; write answers to unanswered questions",
        feature="learned_answers",
    ),
    Permission(
        "learned_answers.approve",
        "Learned answers",
        "Approve or reject learned answers into knowledge",
        ("learned_answers.review",),
        feature="learned_answers",
    ),
    Permission(
        "conversations.view", "Conversations", "Read conversations and the sources of answers"
    ),
    Permission(
        "handoff.view",
        "Handoff",
        "See handed-over chats in the handoff inbox",
        feature="human_handoff",
    ),
    Permission(
        "handoff.reply",
        "Handoff",
        "Reply to, resolve and reopen handed-over chats",
        ("handoff.view",),
        feature="human_handoff",
    ),
    Permission(
        "handoff.all",
        "Handoff",
        "See every handed-over chat, not only their own query types",
        ("handoff.view",),
        feature="human_handoff",
    ),
    Permission(
        "handoff.manage",
        "Handoff",
        "Assign chats to others and act on anyone's chats",
        ("handoff.reply", "handoff.all"),
        feature="human_handoff",
    ),
    Permission(
        "handoff.specialist",
        "Handoff",
        "Be a specialist: answer chats of their query types, Available switch",
        ("handoff.reply",),
        feature="human_handoff",
    ),
    Permission(
        "query_types.manage",
        "Handoff",
        "Create and change query types and their specialists",
        feature="human_handoff",
    ),
    Permission("analytics.view", "Analytics", "See analytics and plan usage"),
    Permission("branding.view", "Branding", "Open the Branding page"),
    Permission(
        "branding.edit", "Branding", "Change branding and the welcome message", ("branding.view",)
    ),
    Permission(
        "api_keys.manage", "Install", "Website domains, the install code and developer keys"
    ),
    Permission(
        "team.manage", "Team", "Add teammates, change their role, reset passwords, deactivate"
    ),
    Permission("audit.view", "Team", "See the audit log"),
)

ALL = frozenset(permission.key for permission in PERMISSIONS)
BY_KEY = {permission.key: permission for permission in PERMISSIONS}

# Admins answer handed-over chats by default (Aarti, 2026-12-29); they read only the chats
# handed over to them, not every conversation. The owner can untick it per role.
_ADMIN = ALL - {"conversations.view"}

# The fixed roles' rights from before 0033 (they stay the default of each ready-made role)
DEFAULTS: dict[str, frozenset[str]] = {
    "admin": frozenset(_ADMIN),
    "knowledge_editor": frozenset({"knowledge.view", "knowledge.edit", "learned_answers.review"}),
    "agent": frozenset(
        {
            "conversations.view",
            "handoff.view",
            "handoff.reply",
            "handoff.specialist",
            "branding.view",
        }
    ),
    "viewer": frozenset({"knowledge.view", "handoff.view", "handoff.all", "analytics.view"}),
}

# The ready-made roles an owner can change (Viewer is no longer offered: decision 0011)
EDITABLE_BUILTINS = ("admin", "knowledge_editor", "agent")


def missing_needs(keys: set[str]) -> dict[str, list[str]]:
    """{permission: [what it needs but is not ticked]} for a set of permissions."""
    return {
        key: [need for need in BY_KEY[key].needs if need not in keys]
        for key in sorted(keys)
        if any(need not in keys for need in BY_KEY[key].needs)
    }
