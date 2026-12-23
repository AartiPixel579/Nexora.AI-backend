"""Restore, permanent delete and audit events of form templates (B26; forms.yaml)."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from django.conf import settings
from django.core.management import call_command

from form_templates import storage, views
from form_templates.management.commands import delete_leftover_template_files as leftovers
from form_templates.models import FormTemplate, FormTemplateVersion
from platform_common.tenancy.db import tenant_transaction
from tests.conftest import TENANT_A, TENANT_B, stored_keys, template_body

pytestmark = pytest.mark.django_db
URL = "/v1/forms/templates"


@pytest.fixture
def events(monkeypatch):
    """Audit events as they would be sent to core (sent at once instead of in a thread)."""
    sent = []

    class NowThread:
        def __init__(self, target, args, daemon):
            self.target, self.args = target, args

        def start(self):
            self.target(*self.args)

    monkeypatch.setattr(views.threading, "Thread", NowThread)
    monkeypatch.setattr(views.audit, "send", lambda tenant, event: sent.append((tenant, event)))
    return sent


@pytest.fixture
def committed(django_capture_on_commit_callbacks):
    """Run each request's after-commit work (audit events, file deletion) like in production."""

    def run(call):
        with django_capture_on_commit_callbacks(execute=True):
            return call()

    return run


def create(client, committed, **changes):
    response = committed(lambda: client.post(URL, template_body(**changes), format="json"))
    assert response.status_code == 201, response.content
    return response.json()


def conflict_reason(response):
    assert response.status_code == 409, response.content
    error = response.json()["error"]
    assert error["code"] == "conflict"
    return error["details"]["reason"]


def exists(template_id, tenant_id=TENANT_A):
    with tenant_transaction(tenant_id):
        return FormTemplate.objects.filter(id=template_id).exists()


# ---------------------------------------------------------------- restore


def test_restore_makes_an_archived_template_active_again(admin, committed, events):
    template = create(admin, committed)
    url = f"{URL}/{template['id']}"
    admin.delete(url)

    response = committed(lambda: admin.post(f"{url}/restore"))

    assert response.status_code == 200, response.content
    assert response.json()["status"] == "active"
    assert response.json()["version"] == 1  # the same version, no new one
    # and it can be changed again
    assert admin.patch(url, {"name": "KYC form v2"}, format="json").status_code == 200


def test_restoring_an_active_template_is_a_conflict(admin, committed):
    template = create(admin, committed)
    assert conflict_reason(admin.post(f"{URL}/{template['id']}/restore")) == "already_active"


def test_archived_and_archived_again_have_their_reasons(admin, committed):
    url = f"{URL}/{create(admin, committed)['id']}"
    admin.delete(url)

    assert conflict_reason(admin.patch(url, {"name": "New"}, format="json")) == "archived"
    assert conflict_reason(admin.delete(url)) == "already_archived"


# ---------------------------------------------------------------- permanent delete


def test_an_archived_template_is_deleted_with_its_versions_and_files(
    admin, committed, uploaded, events
):
    template = create(admin, committed, document_object_key=uploaded())
    url = f"{URL}/{template['id']}"
    admin.patch(url, {"name": "KYC form v2"}, format="json")
    admin.delete(url)
    assert any(template["id"] in key for key in stored_keys(TENANT_A))

    response = committed(lambda: admin.delete(f"{url}?permanent=true"))

    assert response.status_code == 204
    assert not exists(template["id"])
    with tenant_transaction(TENANT_A):
        assert not FormTemplateVersion.objects.filter(template_id=template["id"]).exists()
    assert not any(template["id"] in key for key in stored_keys(TENANT_A))
    assert admin.get(url).status_code == 404


def test_an_active_template_must_be_archived_first(admin, committed):
    template = create(admin, committed)

    response = admin.delete(f"{URL}/{template['id']}?permanent=true")

    assert conflict_reason(response) == "not_archived"
    assert response.json()["error"]["message"] == "Archive the template first."
    assert exists(template["id"])


@pytest.mark.parametrize("value", ["false", "yes", "1", ""])
def test_permanent_only_accepts_true(admin, committed, value):
    template = create(admin, committed)

    response = admin.delete(f"{URL}/{template['id']}?permanent={value}")

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "validation_error"
    assert admin.get(f"{URL}/{template['id']}").json()["status"] == "active"  # nothing done


def test_files_that_could_not_be_deleted_stay_for_the_cleanup(
    admin, committed, uploaded, monkeypatch
):
    template = create(admin, committed, document_object_key=uploaded())
    url = f"{URL}/{template['id']}"
    admin.delete(url)
    monkeypatch.setattr(storage, "storage_client", _broken_client)

    response = committed(lambda: admin.delete(f"{url}?permanent=true"))

    assert response.status_code == 204  # the template is gone anyway
    assert not exists(template["id"])
    monkeypatch.undo()
    assert any(template["id"] in key for key in stored_keys(TENANT_A))


def _broken_client():
    raise ConnectionError("file storage is down")


# ---------------------------------------------------------------- roles and tenants


@pytest.mark.parametrize("role", ["agent", "viewer", "knowledge_editor"])
def test_only_owners_and_admins_restore_or_delete(admin, committed, login_as, role):
    url = f"{URL}/{create(admin, committed)['id']}"
    admin.delete(url)
    other = login_as(role)

    assert other.post(f"{url}/restore").status_code == 403
    assert other.delete(f"{url}?permanent=true").status_code == 403
    assert exists(url.rsplit("/", 1)[1])


def test_another_companys_template_is_not_found(admin, committed, login_as):
    url = f"{URL}/{create(admin, committed)['id']}"
    admin.delete(url)
    other = login_as("owner", tenant_id=TENANT_B)

    assert other.post(f"{url}/restore").status_code == 404
    assert other.delete(f"{url}?permanent=true").status_code == 404
    assert exists(url.rsplit("/", 1)[1])


# ---------------------------------------------------------------- audit events


def test_every_change_is_an_audit_event(admin, committed, events):
    template = create(admin, committed, name="KYC form")
    url = f"{URL}/{template['id']}"
    committed(lambda: admin.patch(url, {"name": "KYC form v2"}, format="json"))
    committed(lambda: admin.delete(url))
    committed(lambda: admin.post(f"{url}/restore"))
    committed(lambda: admin.delete(url))
    committed(lambda: admin.delete(f"{url}?permanent=true"))

    assert [(e["action"], e["metadata"]) for _, e in events] == [
        ("form_template.created", {"name": "KYC form", "version": 1}),
        ("form_template.updated", {"name": "KYC form v2", "version": 2}),
        ("form_template.archived", {"name": "KYC form v2", "version": 2}),
        ("form_template.restored", {"name": "KYC form v2", "version": 2}),
        ("form_template.archived", {"name": "KYC form v2", "version": 2}),
        ("form_template.deleted", {"name": "KYC form v2", "version": 2, "versions": 2}),
    ]
    for tenant, event in events:
        assert tenant == TENANT_A
        assert event["target"] == {"type": "form_template", "id": template["id"]}
        assert event["actor"]["type"] == "user"


def test_a_refused_change_sends_no_event(admin, committed, events):
    template = create(admin, committed)
    events.clear()

    committed(lambda: admin.post(f"{URL}/{template['id']}/restore"))  # 409: already active
    committed(lambda: admin.delete(f"{URL}/{template['id']}?permanent=true"))  # 409

    assert events == []


def test_events_wait_for_the_commit(admin, events):
    # without the commit (the test's transaction is never committed) nothing is sent
    response = admin.post(URL, template_body(), format="json")
    assert response.status_code == 201
    assert events == []


# ---------------------------------------------------------------- leftover files


def put(key: str) -> None:
    storage.storage_client().put_object(Bucket=settings.S3_BUCKET, Key=key, Body=b"%PDF-1.7")


def test_the_cleanup_deletes_folders_of_templates_that_are_gone(admin, committed, uploaded):
    kept = create(admin, committed, document_object_key=uploaded())
    gone = uuid.uuid4()
    put(f"tenants/{TENANT_A}/forms/templates/{gone}/v1/kyc.pdf")
    put(f"tenants/{TENANT_B}/forms/templates/{uuid.uuid4()}/v2/form.docx")
    later = datetime.now(UTC) + timedelta(hours=2)

    folders = leftovers.leftover_folders(now=later)

    assert storage.template_prefix(TENANT_A, gone) in folders
    assert not any(kept["id"] in folder for folder in folders)  # it still exists
    assert len(folders) == 2


def test_the_cleanup_leaves_young_files_alone():
    put(f"tenants/{TENANT_A}/forms/templates/{uuid.uuid4()}/v1/new.pdf")
    assert leftovers.leftover_folders() == []  # may belong to a template being created


def test_the_cleanup_command(capsys, monkeypatch):
    gone = uuid.uuid4()
    put(f"tenants/{TENANT_A}/forms/templates/{gone}/v1/kyc.pdf")
    monkeypatch.setattr(leftovers, "MIN_AGE_MINUTES", 0)

    call_command("delete_leftover_template_files", "--dry-run")
    assert f"would delete tenants/{TENANT_A}/forms/templates/{gone}/" in capsys.readouterr().out
    assert any(str(gone) in key for key in stored_keys(TENANT_A))

    call_command("delete_leftover_template_files")
    assert "1 leftover template folder(s) deleted." in capsys.readouterr().out
    assert not any(str(gone) in key for key in stored_keys(TENANT_A))
