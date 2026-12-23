"""Remove files of templates that no longer exist (B26; forms.yaml: "files that could not be
deleted are retried later, so none are left behind").

A permanent delete removes the template's folder right after the database change. If file
storage was down at that moment, the files stay; this command finds them and removes them:

    python manage.py delete_leftover_template_files            # delete
    python manage.py delete_leftover_template_files --dry-run  # only list

Run it regularly on the deployment (e.g. once a day). It looks at every
tenants/<tenant>/forms/templates/<template>/ folder and checks, as that tenant (Row-Level
Security), whether the template still exists. Folders with a file younger than
MIN_AGE_MINUTES are skipped: their template may still be being created (not committed yet).
"""

import re
import uuid
from datetime import UTC, datetime, timedelta

from django.conf import settings
from django.core.management.base import BaseCommand

from form_templates import storage
from form_templates.models import FormTemplate
from platform_common.tenancy.db import tenant_transaction

MIN_AGE_MINUTES = 60
FOLDER = re.compile(r"^tenants/([0-9a-f-]{36})/forms/templates/([0-9a-f-]{36})/")


def leftover_folders(now: datetime | None = None) -> list[str]:
    """Template folders whose template is gone and whose newest file is old enough."""
    now = now or datetime.now(UTC)
    newest: dict[tuple[uuid.UUID, uuid.UUID], datetime] = {}
    paginator = storage.storage_client().get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=settings.S3_BUCKET, Prefix="tenants/"):
        for item in page.get("Contents", []):
            match = FOLDER.match(item["Key"])
            if not match:
                continue
            try:
                key = (uuid.UUID(match.group(1)), uuid.UUID(match.group(2)))
            except ValueError:
                continue
            changed = item["LastModified"]
            newest[key] = max(newest.get(key, changed), changed)

    gone = []
    for (tenant_id, template_id), changed in sorted(newest.items()):
        if now - changed < timedelta(minutes=MIN_AGE_MINUTES):
            continue
        with tenant_transaction(tenant_id):
            exists = FormTemplate.objects.filter(id=template_id).exists()
        if not exists:
            gone.append(storage.template_prefix(tenant_id, template_id))
    return gone


class Command(BaseCommand):
    help = "Delete the files of form templates that were deleted permanently."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="Only list, delete nothing.")

    def handle(self, *args, dry_run=False, **options):
        folders = leftover_folders()
        failed = 0
        for folder in folders:
            if dry_run:
                self.stdout.write(f"would delete {folder}")
            elif not storage.delete_folder(folder):
                failed += 1
        done = "found" if dry_run else "deleted"
        self.stdout.write(f"{len(folders) - failed} leftover template folder(s) {done}.")
        if failed:
            self.stderr.write(f"{failed} folder(s) could not be deleted; run again later.")
