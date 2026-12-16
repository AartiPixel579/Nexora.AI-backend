"""One row per knowledge source: its current version and whether it was deleted (B16).

docs/contracts/celery-tasks.md, "Writing and deleting chunks": every task that writes chunks,
and ingestion.delete_source, takes the same per-source advisory lock and checks this row, so
a job of an older version, or any job after the source was deleted, never writes chunks.
Not readable by chat-service (only ingestion.chunks is).
"""

from django.db import migrations

from platform_common.tenancy.db import rls_sql

SOURCE_STATE_SQL = """
CREATE TABLE source_state (
    tenant_id  uuid        NOT NULL,
    source_id  uuid        NOT NULL,
    version    integer     NOT NULL CHECK (version >= 1),
    deleted    boolean     NOT NULL DEFAULT false,
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, source_id)
);
"""

RLS_FORWARD, RLS_REVERSE = rls_sql("source_state")


class Migration(migrations.Migration):
    dependencies = [("ingestion", "0001_chunks")]

    operations = [
        migrations.RunSQL(SOURCE_STATE_SQL, "DROP TABLE IF EXISTS source_state;"),
        migrations.RunSQL(RLS_FORWARD, RLS_REVERSE),
    ]
