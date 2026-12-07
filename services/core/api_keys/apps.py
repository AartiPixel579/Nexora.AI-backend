from django.apps import AppConfig


class ApiKeysConfig(AppConfig):
    name = "api_keys"
    verbose_name = "API keys for client companies"

    def ready(self):
        # Registers the two key logins with drf-spectacular (Swagger "Authorize")
        from api_keys import schema  # noqa: F401
