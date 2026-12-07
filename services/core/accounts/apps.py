from django.apps import AppConfig


class AccountsConfig(AppConfig):
    name = "accounts"
    verbose_name = "Accounts (users, roles, login directory)"

    def ready(self):
        # Registers the JWT login with drf-spectacular (Swagger "Authorize" button)
        from accounts import schema  # noqa: F401
