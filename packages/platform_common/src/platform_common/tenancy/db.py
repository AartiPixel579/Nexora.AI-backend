"""Row-Level Security (RLS) support (B09 - Aarti).

How tenant isolation works in the database
------------------------------------------
1. Every tenant-owned table has a ``tenant_id`` column and an RLS policy:
   a row is visible / writable only if ``tenant_id`` equals the setting
   ``app.tenant_id`` of the current transaction. RLS is FORCED, so it also
   applies to the table's owner (nexora_app).
2. The tenant guard below runs before EVERY database query. It copies the
   current tenant (platform_common.tenancy.context) into Postgres with
   ``SELECT set_config('app.tenant_id', <tenant>, true)`` - ``true`` means
   "only for this transaction" (SET LOCAL).
3. No tenant set -> the setting is empty -> the policy matches nothing ->
   zero rows. The database fails closed, never open.

Rules for code
--------------
- Web requests: ATOMIC_REQUESTS=True makes each request one transaction.
- Celery tasks / scripts: wrap the work in ``tenant_transaction(tenant_id)``.
- A query made while a tenant is set but OUTSIDE a transaction is refused
  with TenantQueryOutsideTransaction (SET LOCAL would not stick).

New tenant-owned table? Add ``*rls_operations("<table>")`` to its migration.
The service's tests call ``find_tables_without_rls()`` so a table without RLS
fails CI.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Iterable, Iterator
from contextlib import contextmanager

from django.db import migrations, transaction

from platform_common.tenancy.context import get_current_tenant, tenant_context

TENANT_SETTING = "app.tenant_id"
POLICY_NAME = "tenant_isolation"

_IDENTIFIER = re.compile(r"[a-z_][a-z0-9_]{0,62}")

# The tenant as Postgres sees it: NULL when the setting is missing or empty
_CURRENT_TENANT_SQL = f"NULLIF(current_setting('{TENANT_SETTING}', true), '')::uuid"


# Django's own transaction statements: they touch no table, and after a failed
# query (e.g. one refused by RLS) Postgres accepts nothing else until the
# rollback, so the guard must not run anything before them.
_TRANSACTION_CONTROL = ("SAVEPOINT", "RELEASE SAVEPOINT", "ROLLBACK TO SAVEPOINT")


class TenantQueryOutsideTransaction(RuntimeError):
    """A tenant is set, but the query does not run inside a transaction."""


# ---------------------------------------------------------------------
# 1. The tenant guard: runs before every query
# ---------------------------------------------------------------------
def tenant_guard(execute, sql, params, many, context):
    """Django execute wrapper: tell Postgres the current tenant before each query."""
    connection = context["connection"]
    if connection.vendor != "postgresql" or (
        isinstance(sql, str) and sql.lstrip().upper().startswith(_TRANSACTION_CONTROL)
    ):
        return execute(sql, params, many, context)

    tenant_id = get_current_tenant()
    if not connection.in_atomic_block:
        if tenant_id is not None:
            raise TenantQueryOutsideTransaction(
                "A tenant is set, but this query is not inside a transaction, so "
                "Row-Level Security cannot be applied. Use ATOMIC_REQUESTS (web) or "
                "tenant_transaction() (Celery tasks, scripts)."
            )
        # No tenant and no transaction: nothing to set; RLS tables return no rows.
        return execute(sql, params, many, context)

    raw_cursor = context["cursor"].cursor  # the driver's cursor: no wrappers, no recursion
    raw_cursor.execute(
        "SELECT set_config(%s, %s, true)",
        [TENANT_SETTING, str(tenant_id) if tenant_id is not None else ""],
    )
    return execute(sql, params, many, context)


def install_tenant_guard(sender=None, connection=None, **kwargs) -> None:
    """Add the guard to a database connection (connected to ``connection_created``)."""
    if connection is not None and tenant_guard not in connection.execute_wrappers:
        connection.execute_wrappers.append(tenant_guard)


# ---------------------------------------------------------------------
# 2. Code outside web requests
# ---------------------------------------------------------------------
@contextmanager
def tenant_transaction(tenant_id: uuid.UUID | str, using: str = "default") -> Iterator[uuid.UUID]:
    """Run a block as a tenant, inside one transaction (Celery tasks, scripts).

    with tenant_transaction(tenant_id):
        Document.objects.create(...)
    """
    with tenant_context(tenant_id) as current, transaction.atomic(using=using):
        yield current


# ---------------------------------------------------------------------
# 3. Migrations: switch RLS on for a table
# ---------------------------------------------------------------------
def _check_identifier(name: str) -> str:
    if not _IDENTIFIER.fullmatch(name):
        raise ValueError(f"Not a simple lowercase SQL name: {name!r}")
    return name


def rls_sql(table: str, column: str = "tenant_id") -> tuple[str, str]:
    """SQL to switch RLS on for a table, and SQL to switch it off again."""
    table = _check_identifier(table)
    column = _check_identifier(column)
    forward = (
        f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;\n"
        f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY;\n"
        f"CREATE POLICY {POLICY_NAME} ON {table}\n"
        f"    USING ({column} = {_CURRENT_TENANT_SQL})\n"
        f"    WITH CHECK ({column} = {_CURRENT_TENANT_SQL});"
    )
    reverse = (
        f"DROP POLICY IF EXISTS {POLICY_NAME} ON {table};\n"
        f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY;\n"
        f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY;"
    )
    return forward, reverse


def rls_operations(table: str, column: str = "tenant_id") -> list[migrations.RunSQL]:
    """Migration operations that switch RLS on for a table.

    class Migration(migrations.Migration):
        operations = [*rls_operations("tickets")]
    """
    forward, reverse = rls_sql(table, column)
    return [migrations.RunSQL(forward, reverse)]


# ---------------------------------------------------------------------
# 4. Safety check for tests: every tenant table must have RLS
# ---------------------------------------------------------------------
_TENANT_TABLES_SQL = """
SELECT c.relname,
       c.relrowsecurity,
       c.relforcerowsecurity,
       EXISTS (
           SELECT 1 FROM pg_policy p
           WHERE p.polrelid = c.oid
             AND pg_get_expr(p.polqual, p.polrelid) LIKE %s
             AND pg_get_expr(p.polwithcheck, p.polrelid) LIKE %s
       ) AS has_policy
FROM pg_class c
JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = current_schema()
  AND c.relkind IN ('r', 'p')
  AND (EXISTS (SELECT 1 FROM pg_attribute a
               WHERE a.attrelid = c.oid AND a.attname = 'tenant_id' AND NOT a.attisdropped)
       OR c.relname = ANY(%s))
ORDER BY c.relname
"""


def find_tables_without_rls(
    connection=None,
    *,
    exempt: Iterable[str] = (),
    also_check: Iterable[str] = (),
) -> list[str]:
    """Return a problem description for every tenant table that is not fully protected.

    Checked: every table (and partition) in this service's schema that has a
    ``tenant_id`` column, plus the tables in ``also_check`` (e.g. "tenants").
    Each needs RLS enabled, RLS forced, and a policy that compares with
    app.tenant_id for both reading (USING) and writing (WITH CHECK).
    ``exempt``: documented exceptions (e.g. the login directory).
    """
    if connection is None:
        from django.db import connection as default_connection

        connection = default_connection

    exempt = set(exempt)
    pattern = f"%{TENANT_SETTING}%"
    with connection.cursor() as cursor:
        cursor.execute(_TENANT_TABLES_SQL, [pattern, pattern, list(also_check)])
        rows = cursor.fetchall()

    problems = []
    for table, enabled, forced, has_policy in rows:
        if table in exempt:
            continue
        missing = [
            label
            for label, ok in (
                ("RLS not enabled", enabled),
                ("RLS not forced", forced),
                (f"no policy using {TENANT_SETTING}", has_policy),
            )
            if not ok
        ]
        if missing:
            problems.append(f"{table}: {', '.join(missing)}")
    return problems
