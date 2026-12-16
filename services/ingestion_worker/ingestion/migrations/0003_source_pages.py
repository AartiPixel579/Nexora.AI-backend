"""One row per page of a source version: is it searchable, and is a rich pass still coming
(B15 part 3; decision 0015, points 2, 7 and 9).

- state: open (no text yet, the rich pass will read it), ready (searchable), failed (no
  usable text). A page only goes from open to ready or failed, never back, so the counters
  sent to core only grow.
- rich_pending: an `ingestion.rich_pages` batch will still read this page. When no page of
  the version is pending any more, the job is done: the batch that closes the last page
  sends "ready" (source_state.finished_version makes sure that happens once).
Written under the same per-source advisory lock as the chunks (celery-tasks.md, "Writing and
deleting chunks"). Not readable by chat-service.
"""

from django.db import migrations

from platform_common.tenancy.db import rls_sql

SOURCE_PAGES_SQL = """
CREATE TABLE source_pages (
    tenant_id    uuid        NOT NULL,
    source_id    uuid        NOT NULL,
    version      integer     NOT NULL CHECK (version >= 1),
    page_number  integer     NOT NULL CHECK (page_number >= 1),
    state        text        NOT NULL CHECK (state IN ('open', 'ready', 'failed')),
    rich_pending boolean     NOT NULL DEFAULT false,
    updated_at   timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, source_id, version, page_number),
    -- a page without text is only "open" while a rich pass will still read it
    CHECK (state <> 'open' OR rich_pending)
);
ALTER TABLE source_state ADD COLUMN finished_version integer;
"""

REVERSE_SQL = """
DROP TABLE IF EXISTS source_pages;
ALTER TABLE source_state DROP COLUMN IF EXISTS finished_version;
"""

RLS_FORWARD, RLS_REVERSE = rls_sql("source_pages")


class Migration(migrations.Migration):
    dependencies = [("ingestion", "0002_source_state")]

    operations = [
        migrations.RunSQL(SOURCE_PAGES_SQL, REVERSE_SQL),
        migrations.RunSQL(RLS_FORWARD, RLS_REVERSE),
    ]
