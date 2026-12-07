"""Celery for core-service (B13): only used to SEND jobs, never to run them.

The ingestion worker runs the jobs. Jobs are sent by name, so core-service does not
import the worker's code (docs/contracts/celery-tasks.md). Settings: CELERY_* in
config/settings.py.
"""

from celery import Celery

celery_app = Celery("core-service")
celery_app.config_from_object("django.conf:settings", namespace="CELERY")
