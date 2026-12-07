"""The Celery app of the ingestion worker (B14 - Kiran).

Start (docker-compose does this):
    celery -A config worker -Q ingestion

All settings are CELERY_* values in config/settings.py.
"""

import os

from celery import Celery

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

app = Celery("ingestion_worker")
app.config_from_object("django.conf:settings", namespace="CELERY")
app.autodiscover_tasks(["ingestion"])
