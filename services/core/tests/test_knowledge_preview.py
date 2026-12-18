""" "Preview" in the dashboard: GET /v1/knowledge-sources/{id}/preview.

A document gives a short-lived link to the file (the dashboard shows it, or downloads it), a
website its address, a learned answer its question and answer. Any status but deleting, for
everyone who may see knowledge sources; every preview is in the audit log.
"""

from datetime import timedelta
from urllib.parse import parse_qs, urlsplit

import pytest
from django.conf import settings
from django.utils import timezone

from audit.models import AuditEvent
from knowledge import storage
from platform_common.tenancy.db import tenant_transaction
from tests.conftest import make_source

pytestmark = pytest.mark.django_db


def preview(client, source):
    return client.get(f"/v1/knowledge-sources/{source.id}/preview")


def a_document(tenant, **fields):
    values = {
        "type": "file",
        "name": "Tree permit",
        "url": None,
        "file_name": "tree permit.pdf",
        "content_type": storage.PDF,
        "size_bytes": 802_000,
        "object_key": f"tenants/{tenant.tenant.id}/uploads/0b5b3c7e-1111-4222-8333-944455556666/"
        "tree_permit.pdf",
        "status": "ready",
    }
    values.update(fields)
    return make_source(tenant, **values)


def link_params(url: str) -> dict[str, str]:
    return {key: values[0] for key, values in parse_qs(urlsplit(url).query).items()}


def test_a_document_gives_a_link_for_a_few_minutes(tenant_a, login_as):
    source = a_document(tenant_a)

    response = preview(login_as(tenant_a.owner), source)

    assert response.status_code == 200, response.content
    body = response.json()
    assert body["type"] == "file"
    assert body["file_name"] == "tree permit.pdf"
    assert body["content_type"] == storage.PDF
    assert body["size_bytes"] == 802_000
    assert body["website_url"] is None and body["question"] is None
    link = urlsplit(body["file_url"])
    public = urlsplit(settings.S3_PUBLIC_ENDPOINT_URL)
    assert (link.scheme, link.netloc) == (public.scheme, public.netloc)  # the browser's address
    assert source.object_key in link.path
    params = link_params(body["file_url"])
    assert params["response-content-type"] == storage.PDF
    # never shown as a page on the storage address: the dashboard draws the file
    assert (
        params["response-content-disposition"] == "attachment; filename*=UTF-8''tree%20permit.pdf"
    )
    expires_in = timezone.datetime.fromisoformat(body["expires_at"]) - timezone.now()
    assert timedelta(minutes=4) < expires_in <= timedelta(minutes=5)


def test_any_file_type_gets_a_link_with_its_own_type(tenant_a, login_as):
    source = a_document(tenant_a, file_name="prices.xlsx", content_type="application/x-custom")

    body = preview(login_as(tenant_a.owner), source).json()

    assert link_params(body["file_url"])["response-content-type"] == "application/x-custom"
    assert body["content_type"] == "application/x-custom"


@pytest.mark.parametrize("status", ["pending", "approved", "ingesting", "ready", "failed"])
def test_it_works_in_every_status_but_deleting(tenant_a, login_as, status):
    """Owners look at a document BEFORE they approve it."""
    source = a_document(tenant_a, status=status)

    assert preview(login_as(tenant_a.owner), source).status_code == 200


def test_not_while_the_source_is_being_deleted(tenant_a, login_as):
    source = a_document(tenant_a, status="deleting")

    response = preview(login_as(tenant_a.owner), source)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "conflict"


def test_a_website_gives_its_address(tenant_a, login_as):
    source = make_source(tenant_a, url="https://www.edisonnj.org/document_center/index.php")

    body = preview(login_as(tenant_a.users["knowledge_editor"]), source).json()

    assert body["type"] == "url"
    assert body["website_url"] == "https://www.edisonnj.org/document_center/index.php"
    assert body["file_url"] is None and body["expires_at"] is None


def test_a_learned_answer_gives_its_question_and_answer(tenant_a, login_as):
    source = make_source(
        tenant_a,
        type="learned_answer",
        name="What are your opening hours?",
        url=None,
        content={"question": "What are your opening hours?", "answer": "Mon-Fri, 9 to 6."},
        status="ready",
    )

    body = preview(login_as(tenant_a.users["viewer"]), source).json()

    assert body["type"] == "learned_answer"
    assert body["question"] == "What are your opening hours?"
    assert body["answer"] == "Mon-Fri, 9 to 6."


def test_each_preview_is_in_the_audit_log(tenant_a, login_as):
    source = a_document(tenant_a)

    preview(login_as(tenant_a.users["viewer"]), source)

    with tenant_transaction(tenant_a.tenant.id):
        event = AuditEvent.objects.get(action="knowledge_source.previewed")
    assert event.target_id == str(source.id)
    assert str(event.actor_id) == str(tenant_a.users["viewer"].id)


@pytest.mark.security
def test_another_companys_source_cannot_be_previewed(tenant_a, tenant_b, login_as):
    theirs = a_document(tenant_b)

    response = preview(login_as(tenant_a.owner), theirs)

    assert response.status_code == 404  # not "forbidden": we do not even say it exists


@pytest.mark.security
def test_an_api_key_cannot_preview(tenant_a, api):
    from tests.test_api_key_auth import make_key

    _, key = make_key(tenant_a)
    source = a_document(tenant_a)

    response = api.get(f"/v1/knowledge-sources/{source.id}/preview", HTTP_X_API_KEY=key)

    assert response.status_code == 401
