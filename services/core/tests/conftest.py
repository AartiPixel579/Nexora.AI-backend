"""Shared test data for core-service.

- Two tenants with users of every role (B09, B10).
- Knowledge sources (B13): uploads in the REAL file storage from docker-compose
  (SeaweedFS), deleted again after each test; jobs for the worker are recorded
  instead of being sent to Redis.
"""

import urllib.request
import uuid
from dataclasses import dataclass, field
from urllib.parse import urlsplit, urlunsplit

import httpx
import pytest
from django.conf import settings
from django.test import override_settings
from query_types import services as query_types
from query_types.models import QueryType
from rest_framework.test import APIClient

from accounts.models import User
from accounts.tokens import issue_access_token
from knowledge import jobs, storage
from knowledge.models import KnowledgeSource
from knowledge_candidates.models import KnowledgeCandidate
from platform_common.tenancy.db import tenant_transaction
from platform_common.tenancy.service_token import SERVICE_TOKEN_HEADER, create_service_token
from tenants.models import Tenant
from tickets import delivery
from tickets.models import Ticket

PASSWORD = "Blue-Kettle-Sings-42"  # passes the password rules


@pytest.fixture(autouse=True)
def fast_password_hashing(settings):
    # Real hashing is slow on purpose; tests do not need that
    settings.PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]


@pytest.fixture(autouse=True)
def replies_are_only_logged(settings):
    # No chat-service in core's tests: agent replies are logged unless fake_chat is used
    settings.TICKET_REPLY_DELIVERY = "log"


@dataclass
class TenantData:
    tenant: Tenant
    owner: User
    agent: User
    users: dict[str, User] = field(default_factory=dict)  # one user per role


def make_tenant(name: str, slug: str) -> TenantData:
    """Create a tenant with one user per role - the way B10's register will."""
    tenant_id = uuid.uuid4()
    with tenant_transaction(tenant_id):
        tenant = Tenant.objects.create(id=tenant_id, name=name)
        users = {
            role: User.objects.create_user(
                tenant=tenant,
                email=f"{role.replace('_', '-')}@{slug}.test",
                name=f"{name} {role.replace('_', ' ').title()}",
                role=role,
                password=PASSWORD,
            )
            for role in User.Role.values
            if role != User.Role.CUSTOM  # a custom role needs a company role (decision 0033)
        }
    return TenantData(tenant=tenant, owner=users["owner"], agent=users["agent"], users=users)


@pytest.fixture
def tenant_a(db) -> TenantData:
    return make_tenant("Acme", "acme")


@pytest.fixture
def tenant_b(db) -> TenantData:
    return make_tenant("Globex", "globex")


@pytest.fixture
def api():
    """A client without a login."""
    return APIClient()


@pytest.fixture
def login_as():
    """login_as(user) -> a client that sends that user's access token."""

    def _client(user: User) -> APIClient:
        client = APIClient()
        # As at login: the token's permissions are read as the user's company (decision 0033)
        with tenant_transaction(user.tenant_id):
            token = issue_access_token(user)
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
        return client

    return _client


# ---------------------------------------------------------------------
# Knowledge sources (B13)
# ---------------------------------------------------------------------
PDF_BYTES = b"%PDF-1.7\n% a tiny test document\n%%EOF\n"
DOCX_BYTES = b"PK\x03\x04 a tiny test document"


def make_source(tenant: TenantData, **fields) -> KnowledgeSource:
    """A website source of this tenant, saved directly (status pending unless given)."""
    values = {"type": "url", "name": "Help centre", "url": "https://example.com/help"}
    values.update(fields)
    with tenant_transaction(tenant.tenant.id):
        return KnowledgeSource.objects.create(tenant=tenant.tenant, **values)


def source_by_id(tenant: TenantData, source_id) -> KnowledgeSource | None:
    """Read a source from the database again (None = the row is gone)."""
    with tenant_transaction(tenant.tenant.id):
        return KnowledgeSource.objects.filter(id=source_id).first()


def reload(source: KnowledgeSource) -> KnowledgeSource | None:
    with tenant_transaction(source.tenant_id):
        return KnowledgeSource.objects.filter(id=source.id).first()


def update_source(tenant: TenantData, source_id, **fields) -> None:
    with tenant_transaction(tenant.tenant.id):
        KnowledgeSource.objects.filter(id=source_id).update(**fields)


class Files:
    """Puts test files into the real file storage and removes them afterwards."""

    def __init__(self):
        self.client = storage.storage_client()
        self.tenants: set[uuid.UUID] = set()

    def upload(self, tenant: TenantData, body=PDF_BYTES, content_type=storage.PDF, name=None):
        """What a client's upload leaves behind: a file under tenants/{id}/uploads/."""
        tenant_id = tenant.tenant.id
        self.tenants.add(tenant_id)
        name_type = content_type if content_type in storage.FILE_TYPES else storage.PDF
        key = storage.upload_key(tenant_id, storage.safe_file_name(name or "guide", name_type))
        self.client.put_object(
            Bucket=settings.S3_BUCKET, Key=key, Body=body, ContentType=content_type
        )
        return key

    def exists(self, key: str) -> bool:
        result = self.client.list_objects_v2(Bucket=settings.S3_BUCKET, Prefix=key)
        return any(item["Key"] == key for item in result.get("Contents", []))

    def read(self, key: str) -> bytes:
        return self.client.get_object(Bucket=settings.S3_BUCKET, Key=key)["Body"].read()

    def put_with_upload_url(self, upload_url: str, body: bytes, content_type: str) -> int:
        """PUT to a pre-signed upload URL, like Postman would; returns the HTTP status.

        The URL is signed for S3_PUBLIC_ENDPOINT_URL (localhost:8333), which a container
        cannot reach, so we connect to S3_ENDPOINT_URL but keep the signed Host header.
        """
        signed = urlsplit(upload_url)
        inside = urlsplit(settings.S3_ENDPOINT_URL)
        url = urlunsplit((inside.scheme, inside.netloc, signed.path, signed.query, ""))
        request = urllib.request.Request(
            url,
            data=body,
            method="PUT",
            headers={"Content-Type": content_type, "Host": signed.netloc},
        )
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status
        except urllib.error.HTTPError as exc:
            return exc.code

    def cleanup(self) -> None:
        for tenant_id in self.tenants:
            prefix = f"tenants/{tenant_id}/"
            result = self.client.list_objects_v2(Bucket=settings.S3_BUCKET, Prefix=prefix)
            for item in result.get("Contents", []):
                self.client.delete_object(Bucket=settings.S3_BUCKET, Key=item["Key"])


@pytest.fixture
def files():
    helper = Files()
    yield helper
    helper.cleanup()


@pytest.fixture
def sent_jobs(monkeypatch):
    """Jobs sent to the worker, recorded instead of sent: [(task name, kwargs, queue)]."""
    sent = []

    def record(name, args=None, kwargs=None, queue=None, **options):
        sent.append((name, kwargs, queue))

    monkeypatch.setattr(jobs.celery_app, "send_task", record)
    return sent


@pytest.fixture
def worker_as():
    """worker_as(tenant) -> a client that calls like the ingestion worker (service token)."""

    def _client(tenant: TenantData | None, service: str = "ingestion-worker") -> APIClient:
        tenant_id = tenant.tenant.id if tenant is not None else None
        with override_settings(SERVICE_NAME=service):  # the token's sender
            token = create_service_token("core-service", tenant_id=tenant_id)
        client = APIClient()
        client.credentials(**{f"HTTP_{SERVICE_TOKEN_HEADER.upper().replace('-', '_')}": token})
        return client

    return _client


# ---------------------------------------------------------------------
# Tickets (B22)
# ---------------------------------------------------------------------
def make_ticket(tenant: TenantData, **fields) -> Ticket:
    """A ticket of this tenant, saved directly (open, nobody assigned, unless given)."""
    values = {"conversation_id": uuid.uuid4(), "reason": "user_requested"}
    values.update(fields)
    if values.get("assignee") is not None and "status" not in fields:
        values["status"] = Ticket.Status.ASSIGNED
    with tenant_transaction(tenant.tenant.id):
        return Ticket.objects.create(tenant=tenant.tenant, **values)


def make_query_type(
    tenant: TenantData, name: str = "Billing", specialists: list[User] = (), **fields
) -> QueryType:
    """A query type of this tenant (decision 0035) with these specialists."""
    with tenant_transaction(tenant.tenant.id):
        query_type = QueryType.objects.create(tenant=tenant.tenant, name=name, **fields)
        query_types.set_specialists(query_type, list(specialists))
        return query_type


def general_type(tenant: TenantData) -> QueryType:
    with tenant_transaction(tenant.tenant.id):
        return query_types.general()


def reload_ticket(ticket: Ticket) -> Ticket:
    with tenant_transaction(ticket.tenant_id):
        return Ticket.objects.select_related("assignee").get(id=ticket.id)


class FakeChatService:
    """Stands in for chat-service's agent-messages endpoint (docs/openapi/chat.yaml)."""

    def __init__(self):
        self.requests: list[httpx.Request] = []
        self.answer: int | Exception = 201

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if isinstance(self.answer, Exception):
            raise self.answer
        if self.answer == 201:
            return httpx.Response(201, json={"message_id": str(uuid.uuid4())})
        return httpx.Response(self.answer, json={"error": {"code": "x", "message": "x"}})


@pytest.fixture
def fake_chat(settings, monkeypatch) -> FakeChatService:
    """Replies are really sent - to this fake chat-service."""
    settings.TICKET_REPLY_DELIVERY = "chat-service"
    settings.CHAT_SERVICE_URL = "http://chat.test:8002"
    fake = FakeChatService()
    monkeypatch.setattr(
        delivery,
        "_http_client",
        lambda: httpx.Client(transport=httpx.MockTransport(fake.handle)),
    )
    return fake


@pytest.fixture
def chat_service_as():
    """chat_service_as(tenant) -> a client that calls like chat-service (service token)."""

    def _client(tenant: TenantData | None, service: str = "chat-service") -> APIClient:
        tenant_id = tenant.tenant.id if tenant is not None else None
        with override_settings(SERVICE_NAME=service):  # the token's sender
            token = create_service_token("core-service", tenant_id=tenant_id)
        client = APIClient()
        client.credentials(**{f"HTTP_{SERVICE_TOKEN_HEADER.upper().replace('-', '_')}": token})
        return client

    return _client


# ---------------------------------------------------------------------
# Knowledge candidates (B25)
# ---------------------------------------------------------------------
def make_candidate(tenant: TenantData, ticket: Ticket | None = None, **fields):
    """A pending candidate of this tenant, saved directly (with its own ticket unless given)."""
    ticket = ticket or make_ticket(tenant, status=Ticket.Status.RESOLVED)
    values = {
        "question": "How do I reset my password?",
        "answer": "Open Settings, choose Security and click Reset password.",
    }
    values.update(fields)
    with tenant_transaction(tenant.tenant.id):
        return KnowledgeCandidate.objects.create(
            tenant=tenant.tenant,
            ticket=ticket,
            conversation_id=ticket.conversation_id,
            **values,
        )


def reload_candidate(candidate: KnowledgeCandidate) -> KnowledgeCandidate:
    with tenant_transaction(candidate.tenant_id):
        return KnowledgeCandidate.objects.select_related("knowledge_source").get(id=candidate.id)
