"""API keys for client companies (B11).

Two kinds (docs/decisions/0010-api-keys.md):
- secret      "sk_..."  the client's own server; header X-API-Key; never in a browser
- publishable "pk_..."  the website widget; header X-Publishable-Key; only from the
                        websites in allowed_domains (checked against the browser Origin)

The full key is shown once (create / rotate) and never stored: only its SHA-256 hash and
the last 4 characters (so people can tell their keys apart).

ApiKey is a tenant table with Row-Level Security. When a request arrives with a key we do
not know the tenant yet, so ApiKeyDirectory maps hash -> tenant first (no RLS, holds no
secret; the same idea as user_directory for logins, decision 0005).
"""

import uuid

from django.conf import settings
from django.db import models


class ApiKey(models.Model):
    class Type(models.TextChoices):
        SECRET = "secret", "Secret (server to server)"
        PUBLISHABLE = "publishable", "Publishable (website widget)"

    PREFIX = {Type.SECRET: "sk_", Type.PUBLISHABLE: "pk_"}

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey("tenants.Tenant", on_delete=models.PROTECT, related_name="+")
    type = models.CharField(max_length=20, choices=Type.choices)
    name = models.CharField(max_length=100)
    key_hash = models.CharField(max_length=64, unique=True)  # SHA-256, hex
    last4 = models.CharField(max_length=4)
    # Exact hosts, e.g. ["shop.example.com"]; only for publishable keys
    allowed_domains = models.JSONField(default=list, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    last_used_at = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)
    replaced_by = models.ForeignKey(
        "self", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )

    class Meta:
        db_table = "api_keys"
        indexes = [models.Index(fields=["tenant", "created_at"], name="api_keys_tenant_created")]

    @property
    def prefix(self) -> str:
        return self.PREFIX[self.type]

    @property
    def is_revoked(self) -> bool:
        return self.revoked_at is not None

    def __str__(self) -> str:
        return f"{self.prefix}...{self.last4} ({self.name})"


class ApiKeyDirectory(models.Model):
    """Key lookup: hash -> tenant and key. No RLS, no secret (see module docstring)."""

    key_hash = models.CharField(max_length=64, primary_key=True)
    tenant_id = models.UUIDField()
    api_key_id = models.UUIDField(unique=True)

    class Meta:
        db_table = "api_key_directory"

    def __str__(self) -> str:
        return f"api key {self.api_key_id}"
