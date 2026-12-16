"""B33 security tests: reaching another company's data without using its URLs.

tests/test_access_checks.py (B29) already tries every {id} URL with another company's
ID. Here the attacker hides the other company in the request BODY or in a TOKEN instead.
Every test passes only if the attack fails.
"""

import uuid
from datetime import timedelta

import jwt
import pytest
from django.conf import settings
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.tokens import ALGORITHM, ISSUER, issue_access_token, issue_token_pair
from audit.models import AuditEvent
from platform_common.tenancy.db import tenant_transaction
from platform_common.tenancy.service_token import SERVICE_TOKEN_HEADER, create_service_token
from tenant_settings import logo
from tests.conftest import make_source, make_ticket, reload, reload_ticket
from tickets.models import Ticket

pytestmark = [pytest.mark.django_db, pytest.mark.security]


def bearer(token: str) -> APIClient:
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
    return client


def claims_of(token: str) -> dict:
    return jwt.decode(token, options={"verify_signature": False})


def signed(claims: dict, key: str | None = None, algorithm: str = ALGORITHM) -> str:
    return jwt.encode(claims, key or settings.JWT_SECRET_KEY, algorithm=algorithm)


# ---------------------------------------------------------------------
# Another company hidden in the request body
# ---------------------------------------------------------------------
def test_a_ticket_cannot_be_assigned_to_another_companys_user(tenant_a, tenant_b, login_as):
    ticket = make_ticket(tenant_a)

    response = login_as(tenant_a.owner).post(
        f"/v1/tickets/{ticket.id}/assign", {"assignee_id": str(tenant_b.agent.id)}, format="json"
    )

    assert response.status_code == 400
    assert reload_ticket(ticket).assignee_id is None


def test_a_source_cannot_use_another_companys_upload(tenant_a, tenant_b, login_as, files):
    theirs = files.upload(tenant_b)
    body = {"type": "file", "name": "Stolen", "object_key": theirs}

    response = login_as(tenant_a.owner).post("/v1/knowledge-sources", body, format="json")

    assert response.status_code == 400
    assert response.json()["error"]["details"]["object_key"] == ["This upload does not exist."]
    assert files.exists(theirs)  # untouched: not moved into company A's folder


def test_a_new_version_cannot_use_another_companys_upload(tenant_a, tenant_b, login_as, files):
    mine = make_source(
        tenant_a,
        type="file",
        name="Guide",
        url=None,
        status="ready",
        object_key=f"tenants/{tenant_a.tenant.id}/sources/guide/v1/guide.pdf",
    )
    theirs = files.upload(tenant_b)

    response = login_as(tenant_a.owner).post(
        f"/v1/knowledge-sources/{mine.id}/new-version", {"object_key": theirs}, format="json"
    )

    assert response.status_code == 400
    assert files.exists(theirs)


def test_settings_cannot_point_at_another_companys_logo(tenant_a, tenant_b, login_as):
    owner = login_as(tenant_a.owner)
    version = owner.get("/v1/tenant/settings").json()["version"]
    theirs = logo.logo_key(tenant_b.tenant.id, "image/png")

    response = owner.patch(
        "/v1/tenant/settings",
        {"expected_version": version, "logo_object_key": theirs},
        format="json",
    )

    assert response.status_code == 400


def test_a_service_cannot_choose_the_tenant_in_the_body(tenant_a, tenant_b, chat_service_as):
    body = {
        "conversation_id": str(uuid.uuid4()),
        "reason": "user_requested",
        "tenant_id": str(tenant_b.tenant.id),  # ignored: the tenant comes from the token
    }

    response = chat_service_as(tenant_a).post("/internal/v1/tickets", body, format="json")

    assert response.status_code == 201
    with tenant_transaction(tenant_b.tenant.id):
        assert not Ticket.objects.exists()
    with tenant_transaction(tenant_a.tenant.id):
        assert Ticket.objects.filter(id=response.json()["id"]).exists()


def test_a_service_cannot_write_audit_events_for_another_company(
    tenant_a, tenant_b, chat_service_as
):
    event = {
        "action": "form.submitted",
        "actor": {"type": "service", "id": "chat-service"},
        "occurred_at": timezone.now().isoformat(),
        "tenant_id": str(tenant_b.tenant.id),  # ignored
    }

    chat_service_as(tenant_a).post("/internal/v1/audit-events", {"events": [event]}, format="json")

    with tenant_transaction(tenant_b.tenant.id):
        assert not AuditEvent.objects.filter(action="form.submitted").exists()


# ---------------------------------------------------------------------
# Forged and misused user tokens
# ---------------------------------------------------------------------
def test_a_token_with_a_changed_tenant_and_no_valid_signature_is_refused(tenant_a, tenant_b):
    claims = claims_of(issue_access_token(tenant_a.owner))
    claims["tenant_id"] = str(tenant_b.tenant.id)

    forged = signed(claims, key="a-guessed-secret-that-is-long-enough-123")

    assert bearer(forged).get("/v1/users").status_code == 401


def test_even_a_validly_signed_token_cannot_mix_a_user_with_another_tenant(tenant_a, tenant_b):
    # If the signing secret ever leaked: company A's user + company B's tenant
    # finds no user (Row-Level Security), so it is still refused
    claims = claims_of(issue_access_token(tenant_a.owner))
    claims["tenant_id"] = str(tenant_b.tenant.id)

    response = bearer(signed(claims)).get("/v1/users")

    assert response.status_code == 401


def test_an_unsigned_alg_none_token_is_refused(tenant_a):
    claims = claims_of(issue_access_token(tenant_a.owner))
    unsigned = jwt.encode(claims, key=None, algorithm="none")

    assert bearer(unsigned).get("/v1/auth/me").status_code == 401


def test_an_expired_token_is_refused(tenant_a):
    claims = claims_of(issue_access_token(tenant_a.owner))
    now = timezone.now()
    claims.update(iat=int((now - timedelta(hours=2)).timestamp()))
    claims.update(exp=int((now - timedelta(hours=1)).timestamp()))

    assert bearer(signed(claims)).get("/v1/auth/me").status_code == 401


def test_a_token_from_another_issuer_is_refused(tenant_a):
    claims = claims_of(issue_access_token(tenant_a.owner))
    claims["iss"] = "not-" + ISSUER

    assert bearer(signed(claims)).get("/v1/auth/me").status_code == 401


def test_a_refresh_token_is_not_an_access_token(tenant_a):
    with tenant_transaction(tenant_a.tenant.id):
        pair = issue_token_pair(tenant_a.owner)

    assert bearer(pair.refresh).get("/v1/auth/me").status_code == 401


def test_an_access_token_is_not_a_refresh_token(tenant_a, api):
    access = issue_access_token(tenant_a.owner)

    response = api.post("/v1/auth/refresh", {"refresh": access}, format="json")

    assert response.status_code == 401


@pytest.mark.parametrize(
    "header",
    ["Bearer", "Bearer ", "Bearer not.a.token", "Basic b3duZXI6cGFzc3dvcmQ=", "Bearer a b"],
)
def test_broken_authorization_headers_are_refused(tenant_a, header):
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=header)

    assert client.get("/v1/auth/me").status_code == 401


# ---------------------------------------------------------------------
# Forged and misused service tokens
# ---------------------------------------------------------------------
def service_client(token: str) -> APIClient:
    client = APIClient()
    client.credentials(**{f"HTTP_{SERVICE_TOKEN_HEADER.upper().replace('-', '_')}": token})
    return client


def test_a_service_token_of_company_a_cannot_read_company_bs_source(tenant_a, tenant_b, worker_as):
    theirs = make_source(tenant_b)

    response = worker_as(tenant_a).get(f"/internal/v1/knowledge-sources/{theirs.id}")

    assert response.status_code == 404


def test_a_service_token_of_company_a_cannot_report_progress_on_company_bs_source(
    tenant_a, tenant_b, worker_as
):
    # Fast-first (0015): a forged "partially_ready" would make B's half-read source
    # searchable and change its page counters
    theirs = make_source(tenant_b, status="ingesting")

    response = worker_as(tenant_a).patch(
        f"/internal/v1/knowledge-sources/{theirs.id}/status",
        {"version": 1, "status": "partially_ready", "pages_total": 9, "pages_ready": 9},
        format="json",
    )

    assert response.status_code == 404
    row = reload(theirs)
    assert (row.status, row.active_version, row.pages_ready) == ("ingesting", None, None)


def test_a_service_token_signed_with_another_secret_is_refused(tenant_a):
    with override_settings(
        SERVICE_NAME="chat-service", SERVICE_TOKEN_SECRET="x" * 48
    ):  # not our secret
        token = create_service_token("core-service", tenant_id=tenant_a.tenant.id)

    response = service_client(token).get("/internal/v1/tenant/settings")

    assert response.status_code == 401


def test_a_service_token_for_another_service_is_refused(tenant_a):
    with override_settings(SERVICE_NAME="chat-service"):
        token = create_service_token("voice-service", tenant_id=tenant_a.tenant.id)

    response = service_client(token).get("/internal/v1/tenant/settings")

    assert response.status_code == 401


def test_a_user_token_in_the_service_header_is_refused(tenant_a):
    response = service_client(issue_access_token(tenant_a.owner)).get(
        "/internal/v1/tenant/settings"
    )

    assert response.status_code == 401
