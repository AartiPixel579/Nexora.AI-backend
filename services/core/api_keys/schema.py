"""Tell drf-spectacular how API keys log in (B11), with the contract's scheme names."""

from drf_spectacular.extensions import OpenApiAuthenticationExtension


class SecretKeyScheme(OpenApiAuthenticationExtension):
    target_class = "api_keys.authentication.SecretKeyAuthentication"
    name = "secretApiKey"

    def get_security_definition(self, auto_schema):
        return {"type": "apiKey", "in": "header", "name": "X-API-Key"}


class PublishableKeyScheme(OpenApiAuthenticationExtension):
    target_class = "api_keys.authentication.PublishableKeyAuthentication"
    name = "publishableKey"

    def get_security_definition(self, auto_schema):
        return {"type": "apiKey", "in": "header", "name": "X-Publishable-Key"}
