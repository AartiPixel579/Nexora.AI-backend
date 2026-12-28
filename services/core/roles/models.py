"""Roles of a company (decision 0033): a name and the permissions the owner ticked.

Two kinds of rows:
- a ready-made role the owner changed (`builtin` = admin / knowledge_editor / agent): only
  saved once the owner changes it; until then the defaults of roles.catalogue apply;
- a role the owner created (`builtin` empty), given to teammates as users.custom_role.
The Owner role has no row: it always has everything.
"""

import uuid

from django.conf import settings
from django.db import models


class Role(models.Model):
    class Builtin(models.TextChoices):
        ADMIN = "admin", "Admin"
        KNOWLEDGE_EDITOR = "knowledge_editor", "Knowledge editor"
        AGENT = "agent", "Handoff specialist"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey("tenants.Tenant", on_delete=models.CASCADE, related_name="roles")
    name = models.CharField(max_length=50)
    builtin = models.CharField(max_length=20, choices=Builtin.choices, null=True, blank=True)
    permissions = models.JSONField(default=list)
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )

    class Meta:
        db_table = "roles"
        ordering = ["created_at", "id"]
        constraints = [
            models.UniqueConstraint(fields=["tenant", "name"], name="roles_unique_name"),
            models.UniqueConstraint(
                fields=["tenant", "builtin"],
                condition=models.Q(builtin__isnull=False),
                name="roles_one_row_per_builtin",
            ),
        ]

    def __str__(self) -> str:
        return f"Role {self.name}"
