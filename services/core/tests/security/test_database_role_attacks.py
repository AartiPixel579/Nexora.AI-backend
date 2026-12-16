"""B33 security tests: the database roles give no more than they must.

chat-service reads knowledge for retrieval (B20) as its own role nexora_chat_reader
(decision 0004). If chat-service were broken into, that role must not open the rest of
core's data: users, password hashes, API keys, tickets, the audit log. And the app role
must never be able to skip Row-Level Security.
"""

import pytest
from django.conf import settings
from django.db import connection

pytestmark = [pytest.mark.django_db, pytest.mark.security]

CHAT_ROLE = settings.CHAT_DB_USER

# Core tables with personal data or secrets (the chat role must read none of them)
CORE_TABLES = [
    "tenants",
    "users",
    "user_directory",
    "refresh_tokens",
    "api_keys",
    "api_key_directory",
    "tenant_settings_versions",
    "knowledge_sources",
    "knowledge_candidates",
    "tickets",
    "ticket_events",
    "audit_events",
    "usage_events",
    "usage_counters",
]


def one(sql, params=None):
    with connection.cursor() as cursor:
        cursor.execute(sql, params or [])
        return cursor.fetchone()


@pytest.fixture
def chat_role():
    if one("SELECT 1 FROM pg_roles WHERE rolname = %s", [CHAT_ROLE]) is None:
        pytest.skip(f"role {CHAT_ROLE} not created here (docker/postgres/init/02-chat-role.sh)")
    return CHAT_ROLE


@pytest.mark.parametrize("table", CORE_TABLES)
def test_the_chat_role_cannot_read_core_tables(chat_role, table):
    assert one("SELECT to_regclass(%s)", [table])[0] is not None  # renamed? update the list

    (may_read,) = one("SELECT has_table_privilege(%s, %s, 'SELECT')", [chat_role, table])

    assert may_read is False


def test_the_chat_role_only_reads_the_active_versions_view(chat_role):
    may_read, may_write = one(
        "SELECT has_table_privilege(%s, 'knowledge_active_versions', 'SELECT'),"
        "       has_table_privilege(%s, 'knowledge_active_versions', 'INSERT,UPDATE,DELETE')",
        [chat_role, chat_role],
    )

    assert (may_read, may_write) == (True, False)


def test_the_chat_role_is_not_powerful(chat_role):
    row = one(
        "SELECT rolsuper, rolbypassrls, rolcreaterole, rolcreatedb FROM pg_roles"
        " WHERE rolname = %s",
        [chat_role],
    )

    assert row == (False, False, False, False)


def test_the_chat_role_cannot_create_tables_in_core(chat_role):
    (may_create,) = one("SELECT has_schema_privilege(%s, current_schema(), 'CREATE')", [chat_role])

    assert may_create is False


def test_the_app_role_cannot_skip_row_level_security():
    row = one("SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user")

    assert row == (False, False)
