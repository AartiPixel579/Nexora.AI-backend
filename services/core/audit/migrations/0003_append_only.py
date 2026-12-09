"""The audit log is append-only (B29): the database itself refuses every UPDATE and
DELETE on audit_events, so not even a bug or a stolen app password can change history.

(TRUNCATE is not blocked: the test database is emptied with it between some tests.)
"""

from django.db import migrations

FORWARD = """
CREATE FUNCTION audit_events_append_only() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'audit_events is append-only: % is not allowed', TG_OP;
END;
$$;

CREATE TRIGGER audit_events_no_changes
BEFORE UPDATE OR DELETE ON audit_events
FOR EACH ROW EXECUTE FUNCTION audit_events_append_only();
"""

REVERSE = """
DROP TRIGGER IF EXISTS audit_events_no_changes ON audit_events;
DROP FUNCTION IF EXISTS audit_events_append_only();
"""


class Migration(migrations.Migration):
    dependencies = [("audit", "0002_rls")]

    operations = [migrations.RunSQL(FORWARD, REVERSE)]
