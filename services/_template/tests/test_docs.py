"""Swagger UI and the OpenAPI schema (B06 "Done when": Swagger UI opens for each service)."""

from django.conf import settings
from django.test import override_settings


@override_settings(API_DOCS_ENABLED=True)
def test_swagger_ui_opens(client):
    response = client.get("/v1/docs/")

    assert response.status_code == 200
    assert response["Content-Type"].startswith("text/html")
    assert 'id="swagger-ui"' in response.content.decode()


@override_settings(API_DOCS_ENABLED=True)
def test_schema_is_openapi_with_this_services_name(client):
    response = client.get("/v1/schema/", headers={"Accept": "application/json"})

    assert response.status_code == 200
    schema = response.json()
    assert schema["openapi"].startswith("3.")
    assert schema["info"]["title"] == f"Nexora.AI {settings.SERVICE_NAME} API"


@override_settings(API_DOCS_ENABLED=False)
def test_docs_are_hidden_when_switched_off(client):
    for url in ("/v1/docs/", "/v1/schema/"):
        response = client.get(url)

        assert response.status_code == 404
        assert response.json()["error"]["code"] == "not_found"
