"""Remove deleted knowledge sources for good once their restore time is over (decision 0034).

Run once a day (Railway cron, like forms-daily):

    python manage.py remove_deleted_sources

For every company: a deleted source whose removed_after has passed gets the job
ingestion.purge_source - the worker removes its files, then asks core to remove the row
(POST /internal/v1/knowledge-sources/{id}/purged). Sources deleted before 0034 (their files
were removed then, so they cannot be restored) first get a removal date KNOWLEDGE_RESTORE_DAYS
from now. Safe to run twice: a source already queued is simply queued again.
"""

from datetime import timedelta

from django.conf import settings
from django.core.management.base import BaseCommand
from django.utils import timezone

from accounts.models import UserDirectory
from knowledge import jobs
from knowledge.models import KnowledgeSource
from platform_common.tenancy.db import tenant_transaction

DELETED = KnowledgeSource.Status.DELETED


class Command(BaseCommand):
    help = "Remove deleted knowledge sources whose restore time is over (decision 0034)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run", action="store_true", help="Only print what would be removed."
        )

    def handle(self, *args, dry_run=False, **options):
        now = timezone.now()
        later = now + timedelta(days=settings.KNOWLEDGE_RESTORE_DAYS)
        # The companies table has Row-Level Security; the login directory lists them all
        tenant_ids = UserDirectory.objects.values_list("tenant_id", flat=True).distinct()
        dated = queued = 0
        for tenant_id in tenant_ids:
            with tenant_transaction(tenant_id):
                undated = KnowledgeSource.objects.filter(status=DELETED, removed_after=None)
                dated += undated.count() if dry_run else undated.update(removed_after=later)
                due = KnowledgeSource.objects.filter(status=DELETED, removed_after__lte=now)
                for source in due:
                    queued += 1
                    self.stdout.write(f"{'Would remove' if dry_run else 'Removing'} {source.id}")
                    if not dry_run:
                        jobs.queue_purge(source)
        self.stdout.write(
            f"Removal date given to {dated} older deleted source(s); "
            f"{queued} source(s) {'would be queued' if dry_run else 'queued'} for removal."
        )
