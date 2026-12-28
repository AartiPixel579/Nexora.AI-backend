"""Reading and changing tenant settings (B12). Views call these; nothing else writes.

- current(tenant)         the live version (creates version 1 with defaults if missing)
- change(...)             a new version with some fields changed ("expected_version" check);
                          it becomes live
- rollback(...)           make an older version live again (no new version)
- cached_for_services()   what other services get, cached in Redis
- crawl_for_worker()      a website's crawl limits + the plan's pages per file (0025)

Crawl limits (decision 0025): depth 2-10, pages 1-1000. Versions saved before that may
hold other values; they are moved into the range whenever settings are read or copied
(history itself is never rewritten). Only the owner changes them (views.py). Making an
older version live brings its crawl limits back too (who may do that: to be decided).

Sources in the chat (decision 0032): `show_sources`, off by default, the owner only
(views.py); chat gives the widget the sources of answers only when it is on. Versions
saved before 0032 have no value: they are shown as off.

Avatar (decision 0039): `avatar` is "mascot" (the Nexora.ai mascot) or "logo" (the uploaded
picture). Choosing the mascot keeps the uploaded logo, so switching back needs no new upload.
"logo" needs a logo; uploading a new logo without saying chooses "logo". Versions saved
before 0039 have no value: "logo" if they had a logo, otherwise "mascot".

Languages (decision 0030): only en, hi, de, es, fr. Older versions are fixed the same way
when read or copied (tenant_settings/languages.py).

Changes lock the tenant's row first, so two saves at the same moment are handled one
after the other: the second one sees the new version and gets 409 (expected_version).
"""

from __future__ import annotations

import logging

from django.core.cache import cache
from django.db import IntegrityError, transaction
from rest_framework.exceptions import ValidationError

from config import features
from platform_common.errors import Conflict
from tenant_settings.languages import FALLBACK_LANGUAGE, SUPPORTED_LANGUAGES, supported_only
from tenant_settings.models import TenantSettingsVersion
from tenants.models import Tenant

logger = logging.getLogger("tenant_settings")

# Everything in a settings snapshot, in the contract's order
FIELDS = (
    "display_name",
    "logo_object_key",
    "colors",
    "chatbot_name",
    "welcome_message",
    "tagline",
    "suggested_questions",
    "languages",
    "default_language",
    "enabled_features",
    "crawl",
    "show_sources",
    "avatar",
)
AVATARS = ("mascot", "logo")

DEFAULT_COLORS = {
    "primary": "#4F46E5",
    "secondary": "#6366F1",
    "background": "#FFFFFF",
    "text": "#111827",
}
# Each feature is switched on by its own task (voice, forms, handoff, learning)
DEFAULT_FEATURES = {"voice": False, "forms": False, "human_handoff": False, "learning": False}
DEFAULT_CRAWL = {"max_pages": 200, "max_depth": 10}
# Shown as tappable chips under the welcome message (decision 0036)
MAX_SUGGESTED_QUESTIONS = 3
MAX_SUGGESTED_QUESTION_LENGTH = 100
CRAWL_RANGES = {"max_pages": (1, 1000), "max_depth": (2, 10)}
# Pages read per PDF/DOCX found on a website, when the plan does not say (the free value)
DEFAULT_WEBSITE_FILE_PAGES = 20
MAX_WEBSITE_FILE_PAGES = 500  # never more than a document upload

# Other services get the cached answer for up to 5 minutes; every change clears it at once
CACHE_SECONDS = 300
_CACHE_KEY = "tenant-settings:{tenant_id}"


def defaults(tenant: Tenant) -> dict:
    return {
        "display_name": tenant.name,
        "logo_object_key": None,
        "colors": dict(DEFAULT_COLORS),
        "chatbot_name": "Assistant",
        "welcome_message": "Hi! How can I help you today?",
        "tagline": None,
        "suggested_questions": [],
        # Every supported language (0030 update 2026-12-24): Branding > Languages is hidden
        # for now, and the chatbot follows each visitor's language among these
        "languages": list(SUPPORTED_LANGUAGES),
        "default_language": FALLBACK_LANGUAGE,
        "enabled_features": dict(DEFAULT_FEATURES),
        "crawl": dict(DEFAULT_CRAWL),
        "show_sources": False,
        "avatar": "mascot",
    }


def _questions(value) -> list[str]:
    if not isinstance(value, list):
        return []
    texts = [item.strip() for item in value if isinstance(item, str) and item.strip()]
    return texts[:MAX_SUGGESTED_QUESTIONS]


def current(tenant: Tenant) -> TenantSettingsVersion:
    """The live settings; version 1 with defaults if the tenant has none yet."""
    latest = _live(tenant) or _latest(tenant)
    if latest is None:
        try:
            with transaction.atomic():  # a savepoint: a parallel first request may win
                latest = TenantSettingsVersion.objects.create(
                    tenant=tenant, version=1, settings=defaults(tenant), change_note="Defaults"
                )
        except IntegrityError:
            latest = _latest(tenant)
    latest.settings = in_range(latest.settings)  # in memory only
    return latest


def in_range(snapshot: dict) -> dict:
    """The snapshot inside today's rules: crawl limits (0025), languages (0030), the
    hidden features switched off (0031), show_sources only when really on (0032) and at most
    three suggested questions (0036; versions from before it have none)."""
    crawl = {**DEFAULT_CRAWL, **(snapshot.get("crawl") or {})}
    fixed = {}
    for name, (low, high) in CRAWL_RANGES.items():
        try:
            fixed[name] = min(max(int(crawl[name]), low), high)
        except (TypeError, ValueError):
            fixed[name] = DEFAULT_CRAWL[name]
    languages, default_language = supported_only(
        snapshot.get("languages"), snapshot.get("default_language")
    )
    return {
        **snapshot,
        "avatar": avatar_of(snapshot),
        "enabled_features": features.visible_flags(snapshot.get("enabled_features")),
        "crawl": fixed,
        "show_sources": snapshot.get("show_sources") is True,
        "suggested_questions": _questions(snapshot.get("suggested_questions")),
        "languages": languages,
        "default_language": default_language,
    }


def avatar_of(snapshot: dict) -> str:
    """The avatar the chat shows (decision 0039): "logo" only with a logo saved."""
    has_logo = bool(snapshot.get("logo_object_key"))
    wanted = snapshot.get("avatar")
    if wanted not in AVATARS:
        wanted = "logo" if has_logo else "mascot"
    return "logo" if wanted == "logo" and has_logo else "mascot"


def crawl_for_worker(tenant: Tenant) -> dict:
    """What the ingestion worker gets for a website (core.yaml InternalCrawlLimits)."""
    from usage.plans import plan_limits

    pages = plan_limits(tenant.plan).get("website_file_pages") or DEFAULT_WEBSITE_FILE_PAGES
    return {
        **current(tenant).settings["crawl"],
        "website_file_pages": max(1, min(int(pages), MAX_WEBSITE_FILE_PAGES)),
    }


def change(tenant: Tenant, *, expected_version: int, changes: dict, user, note=None):
    """A new version with `changes` applied (whole objects are replaced)."""
    _lock(tenant)
    now = current(tenant)
    if expected_version != now.version:
        raise Conflict(
            "The settings were changed in the meantime "
            f"(now version {now.version}). Reload them and try again."
        )
    new_settings = {**now.settings, **changes}
    if "enabled_features" not in changes:
        # Hidden features (0031) are only shown as off: keep what was saved for them
        saved = TenantSettingsVersion.objects.get(pk=now.pk).settings.get("enabled_features")
        new_settings["enabled_features"] = features.saved_flags(
            new_settings["enabled_features"], saved
        )
    new_logo = changes.get("logo_object_key")
    if new_logo and new_logo != now.settings.get("logo_object_key") and "avatar" not in changes:
        new_settings["avatar"] = "logo"  # a new picture is uploaded to be used (0039)
    if new_settings.get("avatar") == "logo" and not new_settings.get("logo_object_key"):
        if "avatar" in changes:  # asked for the logo without one (decision 0039)
            raise ValidationError({"avatar": ["Upload a picture first."]})
        new_settings["avatar"] = "mascot"  # the logo was removed: the mascot again
    if new_settings["default_language"] not in new_settings["languages"]:
        raise ValidationError({"default_language": ["Must be one of the languages."]})
    # Built from the live version; numbered after the newest (an older one may be live)
    number = _latest(tenant).version + 1
    row = _add_version(tenant, number, new_settings, user, note, restored_from=None)
    row.settings = in_range(row.settings)  # as everyone sees it (in memory only)
    return row


def rollback(tenant: Tenant, *, version: int) -> TenantSettingsVersion | None:
    """Make an older version live again; None if that version does not exist.
    No new version is made: the history stays as it is, only the live marker moves."""
    _lock(tenant)
    target = TenantSettingsVersion.objects.filter(tenant=tenant, version=version).first()
    if target is None:
        return None
    _make_live(tenant, target)
    target.settings = in_range(target.settings)  # in memory only
    return target


def _add_version(tenant, number, snapshot, user, note, restored_from):
    created = TenantSettingsVersion.objects.create(
        tenant=tenant,
        version=number,
        settings=snapshot,
        change_note=note,
        restored_from=restored_from,
        created_by=user,
    )
    _make_live(tenant, created)
    return created


def _make_live(tenant, row) -> None:
    TenantSettingsVersion.objects.filter(tenant=tenant, is_live=True).exclude(id=row.id).update(
        is_live=False
    )
    if not row.is_live:
        TenantSettingsVersion.objects.filter(id=row.id).update(is_live=True)
        row.is_live = True
    # Other services must not keep reading the old settings from the cache
    transaction.on_commit(lambda: forget_cached(tenant.id), robust=True)


def _live(tenant):
    return (
        TenantSettingsVersion.objects.select_related("created_by")
        .filter(tenant=tenant, is_live=True)
        .first()
    )


def _latest(tenant):
    return (
        TenantSettingsVersion.objects.select_related("created_by")
        .filter(tenant=tenant)
        .order_by("-version")
        .first()
    )


def _lock(tenant: Tenant) -> None:
    # Until the end of the request: changes of one tenant happen one after the other
    Tenant.objects.select_for_update().filter(id=tenant.id).first()


# ---------------------------------------------------------------------
# Cache for other services (GET /internal/v1/tenant/settings)
# ---------------------------------------------------------------------
def cached_for_services(tenant: Tenant, build) -> dict:
    """The settings as other services get them; `build(version)` makes the response."""
    key = _CACHE_KEY.format(tenant_id=tenant.id)
    try:
        hit = cache.get(key)
    except Exception:  # Redis down: answer from the database
        logger.warning("Settings cache unavailable", exc_info=True)
        hit = None
    if hit is not None:
        return hit
    body = build(current(tenant))
    try:
        cache.set(key, body, CACHE_SECONDS)
    except Exception:
        logger.warning("Settings cache unavailable", exc_info=True)
    return body


def forget_cached(tenant_id) -> None:
    try:
        cache.delete(_CACHE_KEY.format(tenant_id=tenant_id))
    except Exception:
        logger.warning("Could not clear the settings cache of %s", tenant_id, exc_info=True)
