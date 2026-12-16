"""Form templates for the dashboard (B26 part 1; forms.yaml "Templates")."""

import uuid

import pytest
from django.conf import settings

from form_templates import storage
from form_templates.models import FormTemplateVersion
from platform_common.tenancy.db import find_tables_without_rls, tenant_transaction
from tests.conftest import (
    DOCX_BYTES,
    TENANT_A,
    TENANT_B,
    field,
    stored_keys,
    template_body,
)

pytestmark = pytest.mark.django_db
URL = "/v1/forms/templates"


def create(client, **changes):
    response = client.post(URL, template_body(**changes), format="json")
    assert response.status_code == 201, response.content
    return response.json()


def versions(template_id, tenant_id=TENANT_A):
    with tenant_transaction(tenant_id):
        rows = FormTemplateVersion.objects.filter(template_id=template_id).order_by("version")
        return [
            (row.version, [f["key"] for f in row.fields], row.document_file_name) for row in rows
        ]


# ---------------------------------------------------------------- create / read


def test_create_returns_the_template_as_in_the_contract(admin):
    template = create(admin, description="Know your customer")

    assert set(template) == {
        "id", "name", "description", "version", "status", "document_file_name", "fields",
        "created_at", "updated_at",
    }  # fmt: skip
    assert (template["version"], template["status"]) == (1, "active")
    assert template["document_file_name"] is None
    assert template["fields"][0] == {
        "key": "full_name", "label": "Full Name", "type": "text", "required": True,
        "sensitive": False, "prompt": None, "help": None, "choices": None, "rules": {},
    }  # fmt: skip


def test_pan_and_aadhaar_are_always_sensitive(admin):
    template = create(admin, fields=[field("pan", type="pan"), field("aadhaar", type="aadhaar")])

    assert [f["sensitive"] for f in template["fields"]] == [True, True]


def test_get_one_and_unknown_ids(admin, login_as):
    template = create(admin)

    viewer = login_as("viewer")
    assert viewer.get(f"{URL}/{template['id']}").json() == template
    response = viewer.get(f"{URL}/{uuid.uuid4()}")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"


def test_list_is_paged_newest_first_and_filters_by_status(admin):
    first, second, third = (create(admin, name=f"Form {n}") for n in (1, 2, 3))
    admin.delete(f"{URL}/{second['id']}")

    everything = admin.get(URL).json()
    assert [t["name"] for t in everything["items"]] == ["Form 3", "Form 2", "Form 1"]
    assert (everything["total"], everything["page"], everything["page_size"]) == (3, 1, 20)
    active = admin.get(URL, {"status": "active"}).json()
    assert [t["id"] for t in active["items"]] == [third["id"], first["id"]]
    archived = admin.get(URL, {"status": "archived"}).json()
    assert [t["id"] for t in archived["items"]] == [second["id"]]
    assert admin.get(URL, {"page_size": 1, "page": 2}).json()["items"][0]["name"] == "Form 2"
    assert admin.get(URL, {"status": "deleted"}).status_code == 400


def test_names_do_not_need_to_be_unique(admin):
    create(admin, name="KYC form")
    create(admin, name="KYC form")

    assert admin.get(URL).json()["total"] == 2


# ---------------------------------------------------------------- change = new version


def test_every_change_is_a_new_version_and_old_versions_stay(admin):
    template = create(admin)
    url = f"{URL}/{template['id']}"

    renamed = admin.patch(url, {"name": "KYC form 2027"}, format="json").json()
    assert (renamed["version"], renamed["name"]) == (2, "KYC form 2027")
    assert renamed["fields"] == template["fields"]  # not sent: kept

    replaced = admin.patch(url, {"fields": [field("email", type="email")]}, format="json")
    assert replaced.status_code == 200
    assert [f["key"] for f in replaced.json()["fields"]] == ["email"]  # the whole list
    assert versions(template["id"]) == [
        (1, ["full_name", "pan_number"], None),
        (2, ["full_name", "pan_number"], None),
        (3, ["email"], None),
    ]


def test_an_empty_change_is_400(admin):
    template = create(admin)

    response = admin.patch(f"{URL}/{template['id']}", {}, format="json")

    assert response.status_code == 400
    assert admin.get(f"{URL}/{template['id']}").json()["version"] == 1


def test_an_archived_template_cannot_change_or_be_archived_again(admin):
    template = create(admin)
    url = f"{URL}/{template['id']}"

    assert admin.delete(url).status_code == 204
    assert admin.get(url).json()["status"] == "archived"
    for response in (admin.patch(url, {"name": "New"}, format="json"), admin.delete(url)):
        assert response.status_code == 409
        assert response.json()["error"]["code"] == "conflict"


# ---------------------------------------------------------------- documents


def test_a_template_with_an_uploaded_document(admin, uploaded, django_capture_on_commit_callbacks):
    key = uploaded("C:\\Forms\\KYC form (2026).pdf")

    with django_capture_on_commit_callbacks(execute=True):  # the used upload is deleted then
        template = create(admin, document_object_key=key)

    assert template["document_file_name"] == "KYC_form_2026.pdf"
    assert stored_keys(TENANT_A) == [
        f"tenants/{TENANT_A}/forms/templates/{template['id']}/v1/KYC_form_2026.pdf"
    ]  # copied to the version's folder; the upload itself is gone


def test_document_link_for_admins(admin, uploaded):
    template = create(admin, document_object_key=uploaded())

    response = admin.get(f"{URL}/{template['id']}/document")

    assert response.status_code == 200
    body = response.json()
    assert body["expires_in"] == settings.FORMS_DOWNLOAD_URL_SECONDS
    assert body["download_url"].startswith(settings.S3_PUBLIC_ENDPOINT_URL)
    assert "kyc.pdf" in body["download_url"]


def test_document_link_without_a_document_is_404(admin):
    template = create(admin)

    response = admin.get(f"{URL}/{template['id']}/document")

    assert response.status_code == 404


def test_a_new_document_belongs_to_the_new_version_only(
    admin, uploaded, django_capture_on_commit_callbacks
):
    with django_capture_on_commit_callbacks(execute=True):  # used uploads are deleted then
        template = create(admin, document_object_key=uploaded())
        url = f"{URL}/{template['id']}"
        admin.patch(url, {"name": "Renamed"}, format="json")  # v2 keeps v1's file
        new_key = uploaded("new.docx", storage.DOCX, DOCX_BYTES)
        v3 = admin.patch(url, {"document_object_key": new_key}, format="json").json()
        v4 = admin.patch(url, {"document_object_key": None}, format="json").json()

    assert (v3["document_file_name"], v4["document_file_name"]) == ("new.docx", None)
    assert [name for _, _, name in versions(template["id"])] == [
        "kyc.pdf", "kyc.pdf", "new.docx", None,
    ]  # fmt: skip
    assert stored_keys(TENANT_A) == [
        f"tenants/{TENANT_A}/forms/templates/{template['id']}/v1/kyc.pdf",
        f"tenants/{TENANT_A}/forms/templates/{template['id']}/v3/new.docx",
    ]
    archived = admin.delete(url)
    assert archived.status_code == 204  # still reachable after archiving:
    assert admin.get(f"{url}/document").status_code == 404  # v4 has no document


@pytest.mark.parametrize(
    "problem",
    ["not uploaded", "made up", "other tenant", "not a pdf"],
)
def test_bad_document_keys_are_400(admin, uploaded, login_as, problem):
    if problem == "not uploaded":
        response = admin.post(
            "/v1/forms/templates/upload-url",
            {"file_name": "a.pdf", "content_type": storage.PDF, "size_bytes": 10},
            format="json",
        )
        key = response.json()["object_key"]
    elif problem == "made up":
        key = f"tenants/{TENANT_A}/forms/templates/x/v1/a.pdf"
    elif problem == "other tenant":
        key = uploaded(client=login_as("admin", TENANT_B))
    else:
        key = uploaded("fake.pdf", storage.PDF, b"hello, not a pdf")

    response = admin.post(URL, template_body(document_object_key=key), format="json")

    assert response.status_code == 400
    assert list(response.json()["error"]["details"]) == ["document_object_key"]


def test_upload_link_checks_type_and_size(admin):
    def ask(**body):
        body = {"file_name": "a.pdf", "content_type": storage.PDF, "size_bytes": 10, **body}
        return admin.post("/v1/forms/templates/upload-url", body, format="json")

    ok = ask()
    assert ok.status_code == 200
    assert ok.json()["object_key"].startswith(f"tenants/{TENANT_A}/forms/uploads/")
    assert ask(content_type="image/png").status_code == 400
    assert ask(size_bytes=settings.FORMS_MAX_UPLOAD_BYTES + 1).status_code == 400
    assert ask(size_bytes=0).status_code == 400


# ---------------------------------------------------------------- tenants


def test_another_tenant_sees_nothing(admin, login_as):
    template = create(admin)
    other = login_as("admin", TENANT_B)

    assert other.get(URL).json()["total"] == 0
    url = f"{URL}/{template['id']}"
    for response in (
        other.get(url),
        other.patch(url, {"name": "Taken over"}, format="json"),
        other.delete(url),
        other.get(f"{url}/document"),
    ):
        assert response.status_code == 404
    assert admin.get(url).json()["name"] == "KYC form"


def test_every_forms_table_has_row_level_security():
    assert find_tables_without_rls() == []
