"""URL routes of this service. Each task adds its own endpoints here."""

from django.urls import path

from config import views

urlpatterns = [
    path("health/", views.health, name="health"),
]
