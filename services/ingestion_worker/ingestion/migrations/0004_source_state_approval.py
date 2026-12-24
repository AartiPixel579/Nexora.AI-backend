"""Jobs are ordered by when they were approved, not by version number (Kiran, 2026-12-24).

Version numbers can go DOWN: "make an older version live" (decision 0027) sets a source back
from v3 to v2, and a restored deleted source (decision 0034) must start again after the
delete. So source_state remembers:
- approved_at: core's approval time of the job that started last. A job may start only when
  its approval is the same or newer (an older approval = a job queued before a newer one).
- deleted_at: core's time of the approved delete, with the deleted mark. After a delete only
  a job approved later (an approved restore) may start; it clears the mark.
Rows written before this migration have neither: the old rule (version numbers) applies.
"""

from django.db import migrations

FORWARD = """
ALTER TABLE source_state ADD COLUMN approved_at timestamptz;
ALTER TABLE source_state ADD COLUMN deleted_at timestamptz;
"""

REVERSE = """
ALTER TABLE source_state DROP COLUMN IF EXISTS deleted_at;
ALTER TABLE source_state DROP COLUMN IF EXISTS approved_at;
"""


class Migration(migrations.Migration):
    dependencies = [("ingestion", "0003_source_pages")]

    operations = [migrations.RunSQL(FORWARD, REVERSE)]
