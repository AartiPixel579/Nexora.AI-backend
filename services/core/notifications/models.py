"""The notification bell (decision 0028): only "when did this user last mark everything as
read". The notifications themselves are worked out from data that exists already."""

import uuid

from django.conf import settings
from django.db import models


class NotificationState(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey("tenants.Tenant", on_delete=models.PROTECT, related_name="+")
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="notification_state"
    )
    read_at = models.DateTimeField()

    class Meta:
        db_table = "notification_states"

    def __str__(self) -> str:
        return f"{self.user_id} read {self.read_at:%Y-%m-%d %H:%M}"
