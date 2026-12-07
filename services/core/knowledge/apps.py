from django.apps import AppConfig


class KnowledgeConfig(AppConfig):
    name = "knowledge"
    verbose_name = "Knowledge sources (websites and documents)"

    def ready(self):
        # Registers the service-token login with drf-spectacular (internal endpoints)
        from knowledge import schema  # noqa: F401
