"""Shared test data for core-service: two tenants, each with users (B09)."""

import uuid
from dataclasses import dataclass

import pytest

from accounts.models import User
from platform_common.tenancy.db import tenant_transaction
from tenants.models import Tenant


@dataclass
class TenantData:
    tenant: Tenant
    owner: User
    agent: User


def make_tenant(name: str, slug: str) -> TenantData:
    """Create a tenant with an owner and an agent - the way B10's register will."""
    tenant_id = uuid.uuid4()
    with tenant_transaction(tenant_id):
        tenant = Tenant.objects.create(id=tenant_id, name=name)
        owner = User.objects.create_user(
            tenant=tenant, email=f"owner@{slug}.test", name=f"{name} Owner", role="owner"
        )
        agent = User.objects.create_user(
            tenant=tenant, email=f"agent@{slug}.test", name=f"{name} Agent", role="agent"
        )
    return TenantData(tenant=tenant, owner=owner, agent=agent)


@pytest.fixture
def tenant_a(db) -> TenantData:
    return make_tenant("Acme", "acme")


@pytest.fixture
def tenant_b(db) -> TenantData:
    return make_tenant("Globex", "globex")
