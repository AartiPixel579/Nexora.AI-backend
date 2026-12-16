"""Shared test data for forms-service (B26).

- Dashboard logins are real access tokens, made the way core makes them
  (platform_common.user_token, decision 0023): one per role, for two tenants.
- Template documents go to the REAL file storage from docker-compose (SeaweedFS) and are
  deleted again after each test.
"""

import urllib.request
import uuid
from urllib.parse import urlsplit, urlunsplit

import pytest
from django.conf import settings
from rest_framework.test import APIClient

from form_templates import storage
from platform_common.user_token import create_access_token

PDF_BYTES = b"%PDF-1.4\n% a tiny test document\n"
DOCX_BYTES = b"PK\x03\x04 a tiny test docx"
TENANT_A = uuid.UUID("aaaaaaaa-0000-0000-0000-00000000000a")
TENANT_B = uuid.UUID("bbbbbbbb-0000-0000-0000-00000000000b")


def client_for(tenant_id: uuid.UUID, role: str, user_id: uuid.UUID | None = None) -> APIClient:
    client = APIClient()
    token = create_access_token(user_id or uuid.uuid4(), tenant_id, role)
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
    return client


@pytest.fixture
def api():
    return APIClient()


@pytest.fixture
def login_as():
    """login_as("admin") -> a client logged in as an admin of tenant A."""

    def login(role: str = "admin", tenant_id: uuid.UUID = TENANT_A) -> APIClient:
        return client_for(tenant_id, role)

    return login


@pytest.fixture
def admin(login_as):
    return login_as("admin")


def field(key="full_name", **changes) -> dict:
    """A valid field as the dashboard sends it."""
    data = {"key": key, "label": key.replace("_", " ").title(), "type": "text",
            "required": True, "sensitive": False}  # fmt: skip
    data.update(changes)
    return data


def template_body(**changes) -> dict:
    body = {"name": "KYC form", "fields": [field(), field("pan_number", type="pan")]}
    body.update(changes)
    return body


def put_file(upload_url: str, content_type: str, data: bytes) -> None:
    """Upload like the browser would. The link is signed for S3_PUBLIC_ENDPOINT_URL
    (localhost:8333), which a container cannot reach: connect to S3_ENDPOINT_URL but keep
    the signed Host header (it is part of the signature)."""
    signed = urlsplit(upload_url)
    inside = urlsplit(settings.S3_ENDPOINT_URL)
    url = urlunsplit(signed._replace(scheme=inside.scheme, netloc=inside.netloc))
    request = urllib.request.Request(
        url, data=data, method="PUT", headers={"Content-Type": content_type, "Host": signed.netloc}
    )
    with urllib.request.urlopen(request, timeout=10) as response:  # noqa: S310 - test only
        assert response.status == 200


@pytest.fixture
def uploaded(admin):
    """uploaded() -> the object_key of a document uploaded through the API's upload link."""

    def upload(name="kyc.pdf", content_type=storage.PDF, data=PDF_BYTES, client=None) -> str:
        response = (client or admin).post(
            "/v1/forms/templates/upload-url",
            {"file_name": name, "content_type": content_type, "size_bytes": len(data)},
            format="json",
        )
        assert response.status_code == 200, response.content
        put_file(response.json()["upload_url"], content_type, data)
        return response.json()["object_key"]

    return upload


def stored_keys(tenant_id: uuid.UUID) -> list[str]:
    listing = storage.storage_client().list_objects_v2(
        Bucket=settings.S3_BUCKET, Prefix=f"tenants/{tenant_id}/forms/"
    )
    return sorted(item["Key"] for item in listing.get("Contents", []))


@pytest.fixture(autouse=True)
def clean_storage():
    yield
    client = storage.storage_client()
    for tenant_id in (TENANT_A, TENANT_B):
        for key in stored_keys(tenant_id):
            client.delete_object(Bucket=settings.S3_BUCKET, Key=key)
