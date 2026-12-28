"""Query types and their specialists (decision 0035).

The owner describes the kinds of questions the company gets (Technical, Pricing, ...) and
ticks who answers each kind. When the chatbot hands a question over, chat-service sorts it
into one of these and core routes it to an available specialist of that type.

Every company has one "General" type (`is_general`): questions that fit no other type go
there, and while it has no specialists the company's owners answer them. It is created with
the company, or on first use for companies from before 0035 (services.general).

Tenant-owned tables with Row-Level Security (migrations/0002_rls.py).
"""

import uuid

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.db.models.functions import Lower


class QueryType(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey("tenants.Tenant", on_delete=models.CASCADE, related_name="+")
    name = models.CharField(max_length=50)
    # One line each; the AI sorts questions by them
    description = models.CharField(max_length=300)
    example = models.CharField(max_length=300, blank=True, default="")
    is_general = models.BooleanField(default=False)
    specialists = models.ManyToManyField(
        settings.AUTH_USER_MODEL, through="QueryTypeSpecialist", related_name="query_types"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "query_types"
        ordering = ["-is_general", Lower("name"), "id"]
        constraints = [
            models.UniqueConstraint(
                "tenant", Lower("name"), name="query_types_name_unique_in_tenant"
            ),
            models.UniqueConstraint(
                fields=["tenant"],
                condition=Q(is_general=True),
                name="query_types_one_general_per_tenant",
            ),
        ]

    def __str__(self) -> str:
        return self.name


class QueryTypeSpecialist(models.Model):
    """A teammate who answers handed-over questions of one query type."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey("tenants.Tenant", on_delete=models.CASCADE, related_name="+")
    query_type = models.ForeignKey(QueryType, on_delete=models.CASCADE, related_name="+")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")

    class Meta:
        db_table = "query_type_specialists"
        constraints = [
            models.UniqueConstraint(
                fields=["query_type", "user"], name="query_type_specialists_unique"
            )
        ]
