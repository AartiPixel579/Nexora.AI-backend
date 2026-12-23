"""Hiding unfinished features (decision 0031).

HIDDEN_FEATURES (environment, comma list) switches features off for every company, e.g. on
the demo. Nothing is deleted: removing a name from the list brings the feature back.

- forms            the dashboard hides Forms; the chatbot gets enabled_features.forms = false
- learned_answers  /v1/knowledge-candidates answers 404; no "to do" in the bell; the chatbot
                   gets enabled_features.learning = false
- human_handoff    the chatbot gets enabled_features.human_handoff = false (no "talk to a
                   person"); Conversations stays for the owner
- agent_role       nobody can be given the agent role (existing agents keep it)
- viewer_role      nobody can be given the viewer role (existing viewers keep it)

The dashboard reads the list from GET /v1/auth/me (`hidden_features`) and hides the pages.
forms-service is not changed: its pages are only reached from the dashboard.
"""

from __future__ import annotations

from django.conf import settings
from rest_framework.exceptions import NotFound
from rest_framework.permissions import BasePermission

# Which tenant setting flag each hidden feature turns off
SETTING_FLAGS = {"forms": "forms", "learned_answers": "learning", "human_handoff": "human_handoff"}
# Which role each hidden feature takes away
ROLE_FEATURES = {"agent": "agent_role", "viewer": "viewer_role"}
ROLE_NOT_AVAILABLE = "This role is not available yet."


def hidden(name: str) -> bool:
    return name in settings.HIDDEN_FEATURES


def hidden_features() -> list[str]:
    return list(settings.HIDDEN_FEATURES)


def role_available(role: str) -> bool:
    feature = ROLE_FEATURES.get(role)
    return feature is None or not hidden(feature)


def visible_flags(enabled_features: dict) -> dict:
    """A settings snapshot's enabled_features with the hidden ones switched off."""
    flags = dict(enabled_features or {})
    for feature, flag in SETTING_FLAGS.items():
        if hidden(feature) and flag in flags:
            flags[flag] = False
    return flags


def saved_flags(shown: dict, saved: dict | None) -> dict:
    """The flags to save: the shown ones, but the hidden ones as they were saved, so that a
    company's choice comes back when the feature is shown again."""
    flags = dict(shown)
    for feature, flag in SETTING_FLAGS.items():
        if hidden(feature) and saved and flag in saved:
            flags[flag] = saved[flag]
    return flags


class FeatureShown(BasePermission):
    """FeatureShown.of("learned_answers"): 404 while the feature is hidden (as if it did
    not exist). Listed before the role check, so every role gets the same answer."""

    feature = ""

    @classmethod
    def of(cls, feature: str) -> type[FeatureShown]:
        return type(f"FeatureShown_{feature}", (cls,), {"feature": feature})

    def has_permission(self, request, view) -> bool:
        if hidden(self.feature):
            raise NotFound("Not found.")
        return True
