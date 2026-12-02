"""The service talks to Postgres the way docs/decisions/0001 says.

These tests run in this service's own test database (e.g. test_nexora_core),
which nexora_app creates from template1 - so they also prove that the
test database fix (CREATEDB + template1) works.
"""

import pytest
from django.conf import settings
from django.db import connection

pytestmark = pytest.mark.django_db


def _one(sql: str):
    with connection.cursor() as cursor:
        cursor.execute(sql)
        return cursor.fetchone()


def test_connected_as_the_app_user():
    assert _one("SELECT current_user")[0] == settings.DATABASES["default"]["USER"]


def test_app_user_cannot_bypass_row_level_security():
    is_superuser, bypasses_rls = _one(
        "SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user"
    )

    assert is_superuser is False
    assert bypasses_rls is False


def test_tables_go_into_this_services_schema():
    assert _one("SELECT current_schema()")[0] == settings.DB_SCHEMA


def test_pgvector_is_available():
    assert _one("SELECT '[1,2,3]'::vector::text")[0] == "[1,2,3]"


def test_database_time_zone_is_utc():
    assert _one("SHOW TIME ZONE")[0] == "UTC"
