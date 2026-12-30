"""Pictures for chat-service (decision 0041): which sources are pictures, and a short-lived
link to show one to a visitor. Calls look like chat's (a service token from chat-service).
"""

from urllib.parse import parse_qs, urlsplit

import pytest
from django.conf import settings
from django.utils import timezone

from knowledge import storage
from knowledge.models import KnowledgeSourceVersion
from platform_common.tenancy.db import tenant_transaction
from tests.conftest import make_source

pytestmark = pytest.mark.django_db

IMAGES = "/internal/v1/knowledge-images"


def picture(tenant, name="Lunch menu", content_type=storage.PNG, active=1, **fields):
    """A picture source whose version 1 is answered from (active_version=1 unless None)."""
    source = make_source(
        tenant,
        type="file",
        name=name,
        url=None,
        file_name="menu.png",
        content_type=content_type,
        object_key=f"tenants/{tenant.tenant.id}/sources/x/originals/v1/menu.png",
        status=fields.pop("status", "ready"),
        active_version=active,
        **fields,
    )
    with tenant_transaction(tenant.tenant.id):
        KnowledgeSourceVersion.objects.create(
            tenant=tenant.tenant,
            source=source,
            version=1,
            file_name="menu.png",
            content_type=content_type,
            size_bytes=10,
            object_key=f"tenants/{tenant.tenant.id}/sources/{source.id}/originals/v1/menu.png",
            added_at=timezone.now(),
        )
    return source


@pytest.fixture
def chat_as(worker_as):
    return lambda tenant: worker_as(tenant, service="chat-service")


def test_only_chat_service_may_ask(tenant_a, worker_as, login_as, api):
    source = picture(tenant_a)
    for client in (worker_as(tenant_a), worker_as(None, service="chat-service")):
        assert client.get(IMAGES).status_code == 403
        assert client.get(f"{IMAGES}/{source.id}/url").status_code == 403
    assert login_as(tenant_a.owner).get(IMAGES).status_code == 401
    assert api.get(IMAGES).status_code == 401


def test_the_pictures_the_chatbot_answers_from(tenant_a, chat_as):
    menu = picture(tenant_a, "Lunch menu")
    shop = picture(tenant_a, "Shop front", content_type=storage.JPEG, status="partially_ready")
    picture(tenant_a, "Not ready yet", active=None, status="ingesting")
    picture(tenant_a, "Gone", status="deleted")
    picture(tenant_a, "Price list", content_type=storage.PDF)
    make_source(tenant_a)  # a website

    response = chat_as(tenant_a).get(IMAGES)

    assert response.status_code == 200
    assert response.json() == {
        "items": [
            {"id": str(menu.id), "name": "Lunch menu"},
            {"id": str(shop.id), "name": "Shop front"},
        ]
    }


def test_another_tenants_pictures_are_never_listed_or_linked(tenant_a, tenant_b, chat_as):
    of_b = picture(tenant_b)

    assert chat_as(tenant_a).get(IMAGES).json() == {"items": []}
    assert chat_as(tenant_a).get(f"{IMAGES}/{of_b.id}/url").status_code == 404


def test_a_link_to_the_active_version(tenant_a, chat_as):
    source = picture(tenant_a)

    response = chat_as(tenant_a).get(f"{IMAGES}/{source.id}/url")

    assert response.status_code == 200
    body = response.json()
    assert (body["name"], body["content_type"]) == ("Lunch menu", storage.PNG)
    url = urlsplit(body["url"])
    assert body["url"].startswith(settings.S3_PUBLIC_ENDPOINT_URL)
    assert url.path.endswith(f"/sources/{source.id}/originals/v1/menu.png")
    query = parse_qs(url.query)
    assert query["X-Amz-Expires"] == [str(settings.KNOWLEDGE_IMAGE_URL_SECONDS)]
    assert query["response-content-type"] == ["image/png"]
    assert query["response-content-disposition"] == ["inline"]


@pytest.mark.parametrize(
    "fields",
    [{"status": "deleted"}, {"active": None, "status": "ingesting"}, {"content_type": storage.PDF}],
    ids=["deleted", "not answered from yet", "not a picture"],
)
def test_no_link_for_other_sources(tenant_a, chat_as, fields):
    source = picture(tenant_a, **fields)

    response = chat_as(tenant_a).get(f"{IMAGES}/{source.id}/url")

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"
