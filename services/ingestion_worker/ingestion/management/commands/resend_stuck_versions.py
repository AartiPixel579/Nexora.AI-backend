"""Find source versions stuck in the fast-first flow and report / send them again
(B15 part 3; decision 0015, "Consequences"; celery-tasks.md: "a missing progress or ready
update is sent again by the check for versions stuck in partially_ready").

    python manage.py resend_stuck_versions                # pages quiet for 120 minutes
    python manage.py resend_stuck_versions --minutes 30 --dry-run

Stuck = pages still wait for the rich pass and nothing changed for --minutes (a batch was
lost, e.g. a worker died for good or Redis lost the queue), or the version finished but core
does not say "ready" (core was down when "ready" was sent). Everything it does is safe to
run twice. Production runs it regularly (e.g. every 30 minutes); locally by hand.
"""

from __future__ import annotations

from django.core.management.base import BaseCommand

from ingestion import pipeline
from ingestion.chunk_store import ChunkStore
from ingestion.core_client import CoreClient
from platform_common.tenancy.context import tenant_context


class Command(BaseCommand):
    help = "Report again and resend the rich batches of source versions that look stuck."

    def add_arguments(self, parser):
        parser.add_argument(
            "--minutes",
            type=int,
            default=120,
            help="Minutes without any change before open pages count as stuck (default 120).",
        )
        parser.add_argument(
            "--dry-run", action="store_true", help="Only list what looks stuck; send nothing."
        )

    def handle(self, *args, minutes: int, dry_run: bool, **options):
        store = ChunkStore()
        found = resent = failed = 0
        for tenant_id in store.tenants_with_chunks():
            for source_id, version in store.stuck_versions(tenant_id, quiet_minutes=minutes):
                found += 1
                if dry_run:
                    self.stdout.write(f"tenant {tenant_id} source {source_id} v{version}")
                    continue
                try:
                    with tenant_context(tenant_id):
                        result = pipeline.check_version(
                            tenant_id, source_id, version, core=CoreClient(), store=store
                        )
                except Exception as exc:  # one broken source must not stop the others
                    failed += 1
                    self.stderr.write(f"source {source_id} v{version}: {exc!r}")
                    continue
                if result != "ok":
                    resent += 1
                self.stdout.write(f"source {source_id} v{version}: {result}")
        self.stdout.write(
            f"{found} version(s) checked, {resent} reported again, {failed} error(s)"
            + (" (dry run)" if dry_run else "")
        )
