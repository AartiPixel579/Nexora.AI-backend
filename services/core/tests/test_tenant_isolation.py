"""B09 "Done when": a query run as tenant A cannot see tenant B's data,
even without a filter in the code.

Every test runs as nexora_app (not a superuser, cannot bypass RLS), in a test
database created from template1. The queries below deliberately have NO
.filter(tenant=...): Postgres itself must hide the other tenant's rows.
"""

import pytest
from django.db import DatabaseError, connection, transaction

from accounts.models import User, UserDirectory
from platform_common.tenancy.context import tenant_context
from platform_common.tenancy.db import (
    TenantQueryOutsideTransaction,
    find_tables_without_rls,
    tenant_transaction,
)
from tenants.models import Tenant

pytestmark = pytest.mark.django_db


def emails() -> set[str]:
    return set(User.objects.values_list("email", flat=True))


def emails_of(data) -> set[str]:
    return {user.email for user in data.users.values()}


# ---------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------
def test_tenant_a_sees_only_its_own_users_without_any_filter(tenant_a, tenant_b):
    with tenant_context(tenant_a.tenant.id):
        assert emails() == emails_of(tenant_a)


def test_tenant_b_sees_only_its_own_users_without_any_filter(tenant_a, tenant_b):
    with tenant_context(tenant_b.tenant.id):
        assert emails() == emails_of(tenant_b)


def test_tenant_sees_only_its_own_tenant_row(tenant_a, tenant_b):
    with tenant_context(tenant_a.tenant.id):
        assert list(Tenant.objects.values_list("name", flat=True)) == ["Acme"]


def test_without_a_tenant_nothing_is_visible(tenant_a, tenant_b):
    # Fails closed: no tenant set -> zero rows, never "all rows"
    assert User.objects.count() == 0
    assert Tenant.objects.count() == 0


def test_another_tenants_user_cannot_be_fetched_by_id(tenant_a, tenant_b):
    with tenant_context(tenant_a.tenant.id), pytest.raises(User.DoesNotExist):
        User.objects.get(id=tenant_b.owner.id)


def test_raw_sql_is_filtered_too(tenant_a, tenant_b):
    with tenant_context(tenant_a.tenant.id), connection.cursor() as cursor:
        cursor.execute("SELECT email FROM users")
        rows = {row[0] for row in cursor.fetchall()}

    assert rows == emails_of(tenant_a)


def test_joins_through_the_tenant_relation_are_filtered(tenant_a, tenant_b):
    with tenant_context(tenant_a.tenant.id):
        names = set(User.objects.values_list("tenant__name", flat=True))

    assert names == {"Acme"}


# ---------------------------------------------------------------------
# Writing
# ---------------------------------------------------------------------
def test_cannot_create_a_user_in_another_tenant(tenant_a, tenant_b):
    with tenant_context(tenant_a.tenant.id):
        with pytest.raises(DatabaseError, match="row-level security"), transaction.atomic():
            User.objects.create(
                tenant=tenant_b.tenant, email="spy@acme.test", name="Spy", role="viewer"
            )


def test_cannot_move_a_user_to_another_tenant(tenant_a, tenant_b):
    with tenant_context(tenant_a.tenant.id):
        with pytest.raises(DatabaseError, match="row-level security"), transaction.atomic():
            User.objects.filter(id=tenant_a.agent.id).update(tenant=tenant_b.tenant)


def test_cannot_change_or_delete_another_tenants_users(tenant_a, tenant_b):
    with tenant_context(tenant_a.tenant.id):
        assert User.objects.filter(id=tenant_b.owner.id).update(name="Hacked") == 0
        assert User.objects.filter(id=tenant_b.owner.id).delete()[0] == 0

    with tenant_context(tenant_b.tenant.id):
        assert User.objects.get(id=tenant_b.owner.id).name == tenant_b.owner.name


def test_create_user_refuses_a_different_tenant_context(tenant_a, tenant_b):
    with tenant_context(tenant_a.tenant.id), pytest.raises(ValueError):
        User.objects.create_user(
            tenant=tenant_b.tenant, email="x@globex.test", name="X", role="viewer"
        )


# ---------------------------------------------------------------------
# The guard and the login directory
# ---------------------------------------------------------------------
def test_postgres_gets_the_current_tenant(tenant_a):
    with tenant_context(tenant_a.tenant.id), connection.cursor() as cursor:
        cursor.execute("SELECT current_setting('app.tenant_id', true)")
        assert cursor.fetchone()[0] == str(tenant_a.tenant.id)


def test_login_directory_finds_the_tenant_before_it_is_known(tenant_a, tenant_b):
    # Login (B10) knows only the email: the directory gives the tenant...
    entry = UserDirectory.objects.get(email="agent@globex.test")
    assert entry.tenant_id == tenant_b.tenant.id

    # ...then the user is loaded under RLS as that tenant
    with tenant_context(entry.tenant_id):
        user = User.objects.get(id=entry.user_id)
    assert user.check_password("wrong password") is False


def test_login_directory_holds_no_password():
    columns = {field.name for field in UserDirectory._meta.get_fields()}

    assert columns == {"email", "tenant_id", "user_id"}


def test_emails_are_stored_in_lowercase(tenant_a):
    with tenant_transaction(tenant_a.tenant.id):
        user = User.objects.create_user(
            tenant=tenant_a.tenant, email="  Mixed.Case@Acme.TEST ", name="M", role="viewer"
        )

    assert user.email == "mixed.case@acme.test"
    assert UserDirectory.objects.filter(email="mixed.case@acme.test").exists()


def test_every_tenant_table_has_forced_rls_and_a_policy():
    problems = find_tables_without_rls(
        also_check=["tenants"],
        # The documented exceptions: login and API key lookup (decisions 0005, 0010)
        exempt=["user_directory", "api_key_directory", "company_directory"],  # 0040
    )

    assert problems == []


def test_the_safety_check_notices_a_table_without_rls():
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("CREATE TABLE unprotected_example (id int, tenant_id uuid)")
        problems = find_tables_without_rls()
        transaction.set_rollback(True)

    assert any(problem.startswith("unprotected_example:") for problem in problems)


@pytest.mark.django_db(transaction=True)
def test_tenant_query_outside_a_transaction_is_refused():
    # Here the test is NOT wrapped in a transaction (like code without
    # ATOMIC_REQUESTS / tenant_transaction): the guard must refuse.
    with tenant_context("00000000-0000-0000-0000-000000000001"):
        with pytest.raises(TenantQueryOutsideTransaction):
            User.objects.count()
