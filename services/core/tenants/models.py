"""Tenants: the client companies using Nexora.AI (B09).

Row-Level Security: a tenant can only see its own row (policy on ``id``,
see migrations/0002_rls.py). To create a tenant, set the NEW tenant's ID as
the current tenant first - B10's register endpoint does this:

    tenant_id = uuid.uuid4()
    with tenant_transaction(tenant_id):
        Tenant.objects.create(id=tenant_id, name="Acme")
"""

import uuid

from django.db import models


class Tenant(models.Model):
    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        SUSPENDED = "suspended", "Suspended"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=200)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.ACTIVE)
    # Plan limits are enforced in B31 (usage and quotas)
    plan = models.CharField(max_length=50, default="free")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "tenants"
        ordering = ["created_at", "id"]

    def __str__(self) -> str:
        return f"{self.name} ({self.id})"


def company_key(name: str) -> str:
    """The name as compared for "already registered" (decision 0040): letters and digits
    only, any case and accents kept apart from spacing and punctuation, so "Acme Pvt. Ltd",
    "ACME pvt ltd" and "acme-pvt-ltd" are the same company."""
    return "".join(character for character in name.casefold() if character.isalnum())


class CompanyDirectory(models.Model):
    """Registered company names -> tenant (decision 0040). No RLS, like user_directory: the
    check runs before the new company exists, across all companies; it holds only the
    compared name and the tenant's id."""

    key = models.CharField(max_length=200, primary_key=True)
    tenant_id = models.UUIDField(unique=True)

    class Meta:
        db_table = "company_directory"

    def __str__(self) -> str:
        return self.key
