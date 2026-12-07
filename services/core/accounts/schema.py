"""Tell drf-spectacular how our JWT login works (B10).

Swagger UI (/v1/docs/) then shows an "Authorize" button: paste an access token
from /v1/auth/login there, and every "Try it out" request sends it.
The name "userJwt" is the security scheme's name in docs/openapi/core.yaml.
"""

from drf_spectacular.extensions import OpenApiAuthenticationExtension


class JWTAuthenticationScheme(OpenApiAuthenticationExtension):
    target_class = "accounts.authentication.JWTAuthentication"
    name = "userJwt"

    def get_security_definition(self, auto_schema):
        return {"type": "http", "scheme": "bearer", "bearerFormat": "JWT"}
