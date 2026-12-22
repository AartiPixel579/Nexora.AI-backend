"""Reading and changing tenant settings (B12). Views call these; nothing else writes.

- current(tenant)         the current version (creates version 1 with defaults if missing)
- change(...)             a new version with some fields changed ("expected_version" check)
- rollback(...)           a new version that copies an old one
- cached_for_services()   what other services get, cached in Redis
- crawl_for_worker()      a website's crawl limits + the plan's pages per file (0025)

Crawl limits (decision 0025): depth 2-10, pages 1-1000. Versions saved before that may
hold other values; they are moved into the range whenever settings are read or copied
(history itself is never rewritten). Only the owner changes them (views.py); an admin's
rollback keeps the current crawl limits.

Changes lock the tenant's row first, so two saves at the same moment are handled one
after the other: the second one sees the new version and gets 409 (expected_version).
"""

from __future__ import annotations

import logging

from django.core.cache import cache
from django.db import IntegrityError, transaction
from rest_framework.exceptions import ValidationError

from platform_common.errors import Conflict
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
    "languages",
    "default_language",
    "enabled_features",
    "crawl",
)

DEFAULT_COLORS = {
    "primary": "#4F46E5",
    "secondary": "#6366F1",
    "background": "#FFFFFF",
    "text": "#111827",
}
# Each feature is switched on by its own task (voice, forms, handoff, learning)
DEFAULT_FEATURES = {"voice": False, "forms": False, "human_handoff": False, "learning": False}
DEFAULT_CRAWL = {"max_pages": 200, "max_depth": 10}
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
        "languages": ["en"],
        "default_language": "en",
        "enabled_features": dict(DEFAULT_FEATURES),
        "crawl": dict(DEFAULT_CRAWL),
    }


def current(tenant: Tenant) -> TenantSettingsVersion:
    """The current settings; version 1 with defaults if the tenant has none yet."""
    latest = _latest(tenant)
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
    """The snapshot with its crawl limits inside today's ranges (0025)."""
    crawl = {**DEFAULT_CRAWL, **(snapshot.get("crawl") or {})}
    fixed = {}
    for name, (low, high) in CRAWL_RANGES.items():
        try:
            fixed[name] = min(max(int(crawl[name]), low), high)
        except (TypeError, ValueError):
            fixed[name] = DEFAULT_CRAWL[name]
    return {**snapshot, "crawl": fixed}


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
    if new_settings["default_language"] not in new_settings["languages"]:
        raise ValidationError({"default_language": ["Must be one of the languages."]})
    return _add_version(tenant, now.version + 1, new_settings, user, note, restored_from=None)


def rollback(
    tenant: Tenant, *, version: int, user, note=None, keep_crawl: bool = False
) -> TenantSettingsVersion | None:
    """A new version that copies `version`; None if that version does not exist.
    keep_crawl: keep today's crawl limits (an admin's rollback, decision 0025)."""
    _lock(tenant)
    old = TenantSettingsVersion.objects.filter(tenant=tenant, version=version).first()
    if old is None:
        return None
    now = current(tenant)
    snapshot = in_range(old.settings)
    if keep_crawl:
        snapshot["crawl"] = now.settings["crawl"]
    note = note or f"Rolled back to version {version}"
    return _add_version(tenant, now.version + 1, snapshot, user, note, restored_from=version)


def _add_version(tenant, number, snapshot, user, note, restored_from):
    created = TenantSettingsVersion.objects.create(
        tenant=tenant,
        version=number,
        settings=snapshot,
        change_note=note,
        restored_from=restored_from,
        created_by=user,
    )
    # Other services must not keep reading the old settings from the cache
    transaction.on_commit(lambda: forget_cached(tenant.id), robust=True)
    return created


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
