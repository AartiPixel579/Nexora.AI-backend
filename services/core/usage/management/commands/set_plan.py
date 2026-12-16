"""Change a company's plan (B31; decision 0021). There is no billing yet, so plans are set
by hand when a company buys one:

    python manage.py set_plan <tenant_id> <plan>        e.g. ... set_plan 3f2a... starter

The new limit applies at once; this month's usage is kept (decision 0021). Recorded in the
audit log as tenant.plan_changed.
"""

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from audit.models import AuditEvent
from platform_common.tenancy.db import tenant_transaction
from tenants.models import Tenant


class Command(BaseCommand):
    help = "Change a company's plan (limits: settings.USAGE_PLANS)."

    def add_arguments(self, parser):
        parser.add_argument("tenant_id")
        parser.add_argument("plan", choices=sorted(settings.USAGE_PLANS))

    def handle(self, *args, tenant_id, plan, **options):
        with tenant_transaction(tenant_id):
            tenant = Tenant.objects.filter(id=tenant_id).first()
            if tenant is None:
                raise CommandError(f"No company with ID {tenant_id}.")
            old = tenant.plan
            tenant.plan = plan
            tenant.save(update_fields=["plan", "updated_at"])
            AuditEvent.objects.create(
                tenant_id=tenant.id,
                action="tenant.plan_changed",
                actor_type=AuditEvent.ActorType.SYSTEM,
                actor_id="set_plan",
                target_type="tenant",
                target_id=str(tenant.id),
                occurred_at=timezone.now(),
                source="core-service",
                metadata={"from": old, "to": plan},
            )
        self.stdout.write(f"{tenant.name}: plan {old} -> {plan}")
