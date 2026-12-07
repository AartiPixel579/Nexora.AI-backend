"""Tells drf-spectacular how the internal endpoints log in (B13).

The contract calls it "serviceToken": a token in the X-Service-Token header
(platform_common.tenancy.service_token, B04).
"""

from drf_spectacular.extensions import OpenApiAuthenticationExtension


class ServiceTokenScheme(OpenApiAuthenticationExtension):
    target_class = "platform_common.tenancy.service_token.ServiceTokenAuthentication"
    name = "serviceToken"

    def get_security_definition(self, auto_schema):
        return {"type": "apiKey", "in": "header", "name": "X-Service-Token"}
