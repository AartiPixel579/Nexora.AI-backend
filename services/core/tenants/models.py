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
