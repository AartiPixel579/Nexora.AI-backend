"""Shared test data for core-service: two tenants with users of every role (B09, B10)."""

import uuid
from dataclasses import dataclass, field

import pytest
from rest_framework.test import APIClient

from accounts.models import User
from accounts.tokens import issue_access_token
from platform_common.tenancy.db import tenant_transaction
from tenants.models import Tenant

PASSWORD = "Blue-Kettle-Sings-42"  # passes the password rules


@pytest.fixture(autouse=True)
def fast_password_hashing(settings):
    # Real hashing is slow on purpose; tests do not need that
    settings.PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]


@dataclass
class TenantData:
    tenant: Tenant
    owner: User
    agent: User
    users: dict[str, User] = field(default_factory=dict)  # one user per role


def make_tenant(name: str, slug: str) -> TenantData:
    """Create a tenant with one user per role - the way B10's register will."""
    tenant_id = uuid.uuid4()
    with tenant_transaction(tenant_id):
        tenant = Tenant.objects.create(id=tenant_id, name=name)
        users = {
            role: User.objects.create_user(
                tenant=tenant,
                email=f"{role.replace('_', '-')}@{slug}.test",
                name=f"{name} {role.replace('_', ' ').title()}",
                role=role,
                password=PASSWORD,
            )
            for role in User.Role.values
        }
    return TenantData(tenant=tenant, owner=users["owner"], agent=users["agent"], users=users)


@pytest.fixture
def tenant_a(db) -> TenantData:
    return make_tenant("Acme", "acme")


@pytest.fixture
def tenant_b(db) -> TenantData:
    return make_tenant("Globex", "globex")


@pytest.fixture
def api():
    """A client without a login."""
    return APIClient()


@pytest.fixture
def login_as():
    """login_as(user) -> a client that sends that user's access token."""

    def _client(user: User) -> APIClient:
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {issue_access_token(user)}")
        return client

    return _client
