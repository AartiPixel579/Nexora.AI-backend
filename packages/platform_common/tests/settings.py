"""Minimal Django settings, used ONLY by platform-common's own tests."""

SECRET_KEY = "test-only-not-a-real-secret"
DEBUG = False
ALLOWED_HOSTS = ["testserver"]

INSTALLED_APPS = [
    "django.contrib.contenttypes",
    "django.contrib.auth",
    "rest_framework",
]

# No database needed: platform-common's tests do not touch the database.
DATABASES = {}

ROOT_URLCONF = "tests.urls"

MIDDLEWARE = [
    "platform_common.middleware.RequestContextMiddleware",
]

USE_TZ = True
TIME_ZONE = "UTC"

# platform-common settings (each real service sets these from .env)
SERVICE_NAME = "core-service"
SERVICE_TOKEN_SECRET = "test-only-secret-that-is-at-least-32-characters"
