"""The view knowledge_active_versions for chat-service's retrieval (B20; decision 0004).

One row per source the chatbot may answer from: tenant_id, source_id, active_version.
B20 joins ingestion.chunks to it, so it never shows an old version or a source that is
being deleted. A source with a new version in progress (pending ... partially_ready, or
rejected / failed) keeps its row: the chatbot answers from the previous version meanwhile.

A plain view owned by nexora_app (not security_invoker): knowledge_sources has FORCE ROW
LEVEL SECURITY, so the tenant filter applies through the view too, and chat-service's
read-only role needs SELECT on the view only, never on knowledge_sources itself.

SELECT is granted to that role (settings.CHAT_DB_USER) if it exists. The worker's migration
and docker/postgres/init/02-chat-role.sh grant the same, so the order does not matter.
"""

from django.conf import settings
from django.db import migrations

VIEW = "knowledge_active_versions"

CREATE_VIEW = f"""
CREATE VIEW {VIEW} AS
SELECT tenant_id, id AS source_id, active_version
FROM knowledge_sources
WHERE active_version IS NOT NULL
  AND status <> 'deleting';
"""


def grant_to_chat_role(apps, schema_editor):
    """SELECT on the view for chat-service's read-only role, if the role exists."""
    role = settings.CHAT_DB_USER  # a simple lowercase name (checked in settings)
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", [role])
        if cursor.fetchone() is not None:
            cursor.execute(f'GRANT SELECT ON {VIEW} TO "{role}"')


class Migration(migrations.Migration):
    dependencies = [("knowledge", "0003_fast_first")]

    operations = [
        migrations.RunSQL(CREATE_VIEW, f"DROP VIEW IF EXISTS {VIEW};"),
        migrations.RunPython(grant_to_chat_role, migrations.RunPython.noop),
    ]
