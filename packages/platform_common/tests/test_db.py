"""platform_common.tenancy.db (B09): the tenant guard and the RLS migration SQL.

These tests need no database: the guard is called with small fake objects.
The real Row-Level Security behaviour is tested against Postgres in
core-service (services/core/tests/test_tenant_isolation.py).
"""

import uuid

import pytest

from platform_common.tenancy.context import tenant_context
from platform_common.tenancy.db import (
    TenantQueryOutsideTransaction,
    install_tenant_guard,
    rls_operations,
    rls_sql,
    tenant_guard,
)

TENANT = uuid.UUID("11111111-1111-1111-1111-111111111111")


class FakeRawCursor:
    def __init__(self):
        self.calls = []

    def execute(self, sql, params=None):
        self.calls.append((sql, params))


class FakeCursorWrapper:
    def __init__(self):
        self.cursor = FakeRawCursor()


class FakeConnection:
    def __init__(self, vendor="postgresql", in_atomic_block=True):
        self.vendor = vendor
        self.in_atomic_block = in_atomic_block
        self.execute_wrappers = []


def run_guard(sql="SELECT 1", **connection_kwargs):
    """Call the guard like Django does; return (set_config calls, executed?)."""
    context = {"connection": FakeConnection(**connection_kwargs), "cursor": FakeCursorWrapper()}
    executed = []

    def execute(sql, params, many, context):
        executed.append(sql)
        return "result"

    assert tenant_guard(execute, sql, None, False, context) == "result"
    return context["cursor"].cursor.calls, executed


# ---------------------------------------------------------------------
# The guard
# ---------------------------------------------------------------------
def test_guard_sets_the_current_tenant_before_the_query():
    with tenant_context(TENANT):
        calls, executed = run_guard("SELECT * FROM users")

    assert calls == [("SELECT set_config(%s, %s, true)", ["app.tenant_id", str(TENANT)])]
    assert executed == ["SELECT * FROM users"]


def test_guard_clears_the_setting_when_no_tenant_is_set():
    calls, executed = run_guard()

    assert calls == [("SELECT set_config(%s, %s, true)", ["app.tenant_id", ""])]
    assert executed == ["SELECT 1"]


def test_guard_refuses_a_tenant_query_outside_a_transaction():
    with tenant_context(TENANT), pytest.raises(TenantQueryOutsideTransaction):
        run_guard(in_atomic_block=False)


def test_guard_lets_queries_without_a_tenant_run_outside_a_transaction():
    calls, executed = run_guard(in_atomic_block=False)

    assert calls == []
    assert executed == ["SELECT 1"]


@pytest.mark.parametrize(
    "sql", ['SAVEPOINT "s1"', 'RELEASE SAVEPOINT "s1"', 'ROLLBACK TO SAVEPOINT "s1"']
)
def test_guard_skips_transaction_control_statements(sql):
    with tenant_context(TENANT):
        calls, executed = run_guard(sql)

    assert calls == []
    assert executed == [sql]


def test_guard_does_nothing_on_other_databases():
    with tenant_context(TENANT):
        calls, executed = run_guard(vendor="sqlite", in_atomic_block=False)

    assert calls == []
    assert executed == ["SELECT 1"]


def test_guard_is_installed_only_once_per_connection():
    connection = FakeConnection()

    install_tenant_guard(connection=connection)
    install_tenant_guard(connection=connection)

    assert connection.execute_wrappers == [tenant_guard]


# ---------------------------------------------------------------------
# Migration SQL
# ---------------------------------------------------------------------
def test_rls_sql_enables_forces_and_adds_the_policy():
    forward, reverse = rls_sql("tickets")

    assert "ALTER TABLE tickets ENABLE ROW LEVEL SECURITY;" in forward
    assert "ALTER TABLE tickets FORCE ROW LEVEL SECURITY;" in forward
    assert "CREATE POLICY tenant_isolation ON tickets" in forward
    expected = "tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid"
    assert f"USING ({expected})" in forward
    assert f"WITH CHECK ({expected})" in forward
    assert "DROP POLICY IF EXISTS tenant_isolation ON tickets;" in reverse


def test_rls_sql_can_use_another_column():
    forward, _ = rls_sql("tenants", column="id")

    assert "USING (id = NULLIF(" in forward


@pytest.mark.parametrize("bad", ["Users", "users; DROP TABLE x", "1users", "", "a" * 64])
def test_rls_sql_rejects_unsafe_names(bad):
    with pytest.raises(ValueError):
        rls_sql(bad)


def test_rls_operations_returns_one_runsql_with_a_reverse():
    (operation,) = rls_operations("users")

    assert "FORCE ROW LEVEL SECURITY" in operation.sql
    assert "DISABLE ROW LEVEL SECURITY" in operation.reverse_sql
