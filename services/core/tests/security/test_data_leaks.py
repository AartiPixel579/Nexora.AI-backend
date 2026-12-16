"""B33 security tests: personal data and secrets never leak.

An end user's phone number and email go through a whole support story: a ticket, the
agent's replies, the resolve note, a reopen reason, a learned answer, a reviewer's note,
another service's audit event. Afterwards the raw values must be NOWHERE: not in any
table of the database, not in any log line. Passwords, hashes and keys never come back
in a response either. Every test passes only if nothing leaks.
"""

import logging
import uuid

import pytest
from django.db import connection
from django.utils import timezone

from platform_common.tenancy.db import tenant_transaction
from tests.conftest import PASSWORD, make_ticket

pytestmark = [pytest.mark.django_db, pytest.mark.security]

PHONE = "98765 43210"
EMAIL = "ravi.kumar@gmail.com"
SECRET_WORDS = ("Ravi's refund", "flat 4B")  # free text that must not reach the logs


class Captured(logging.Handler):
    """Collects every log line, with its arguments and any error text."""

    def __init__(self):
        super().__init__(level=logging.DEBUG)
        self.lines: list[str] = []

    def emit(self, record):
        text = record.getMessage()
        if record.exc_info:
            text += "\n" + logging.Formatter().formatException(record.exc_info)
        self.lines.append(text)

    @property
    def text(self) -> str:
        return "\n".join(self.lines)


@pytest.fixture
def logs():
    """Every log line of the test, from our code and from Django (DEBUG and up)."""
    handler = Captured()
    loggers = [logging.getLogger(), logging.getLogger("django")]
    levels = [lg.level for lg in loggers]
    for lg in loggers:
        lg.addHandler(handler)
        lg.setLevel(logging.DEBUG)
    yield handler
    for lg, level in zip(loggers, levels, strict=True):
        lg.removeHandler(handler)
        lg.setLevel(level)


def tables_containing(tenant, value: str) -> list[str]:
    """Every table (of this service's schema) with a row whose text contains value."""
    found = []
    with tenant_transaction(tenant.tenant.id), connection.cursor() as cursor:
        cursor.execute(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = current_schema() AND table_type = 'BASE TABLE'"
        )
        for (table,) in cursor.fetchall():
            cursor.execute(
                f'SELECT count(*) FROM "{table}" t WHERE t::text ILIKE %s', [f"%{value}%"]
            )
            if cursor.fetchone()[0]:
                found.append(table)
    return found


def support_story(tenant, login_as, chat_service_as):
    """A ticket full of personal data, from escalation to a learned answer."""
    chat = chat_service_as(tenant)
    ticket = chat.post(
        "/internal/v1/tickets",
        {"conversation_id": str(uuid.uuid4()), "reason": "user_requested"},
        format="json",
    ).json()
    chat.put(
        f"/internal/v1/tickets/{ticket['id']}/suggestion",
        {"summary": f"How do I get my refund? Reach me at {EMAIL}", "suggested_reply": "Sure."},
        format="json",
    )
    owner = login_as(tenant.owner)
    owner.post(
        f"/v1/tickets/{ticket['id']}/assign", {"assignee_id": str(tenant.owner.id)}, format="json"
    )
    for message in (
        f"{SECRET_WORDS[0]}: call me on {PHONE} or write to {EMAIL}.",
        f"I will send it to {SECRET_WORDS[1]}, phone {PHONE}.",
    ):
        reply = owner.post(
            f"/v1/tickets/{ticket['id']}/replies",
            {"message": message, "used_suggestion": False},
            format="json",
        )
        assert reply.status_code == 201, reply.content
    owner.post(
        f"/v1/tickets/{ticket['id']}/resolve",
        {"offer_as_knowledge": True, "case_specific": False, "note": f"Called {PHONE}"},
        format="json",
    )
    owner.post(
        f"/v1/tickets/{ticket['id']}/reopen", {"reason": f"{EMAIL} wrote again"}, format="json"
    )
    owner.post(
        f"/v1/tickets/{ticket['id']}/resolve",
        {"offer_as_knowledge": True, "case_specific": False},
        format="json",
    )
    candidate = owner.get("/v1/knowledge-candidates").json()["items"][0]
    owner.patch(
        f"/v1/knowledge-candidates/{candidate['id']}",
        {"answer": f"Refunds: write to {EMAIL}."},
        format="json",
    )
    owner.post(
        f"/v1/knowledge-candidates/{candidate['id']}/reject",
        {"note": f"Too personal, mentions {PHONE}"},
        format="json",
    )
    chat_service_as(tenant).post(
        "/internal/v1/audit-events",
        {
            "events": [
                {
                    "action": "conversation.exported",
                    "actor": {"type": "service", "id": "chat-service"},
                    "occurred_at": timezone.now().isoformat(),
                    "metadata": {"note": f"export for {EMAIL}, {PHONE}"},
                }
            ]
        },
        format="json",
    )
    return ticket


# ---------------------------------------------------------------------
# Personal data
# ---------------------------------------------------------------------
@pytest.mark.parametrize("value", [PHONE, EMAIL], ids=["phone", "email"])
def test_raw_personal_data_is_stored_nowhere(tenant_a, login_as, chat_service_as, value):
    support_story(tenant_a, login_as, chat_service_as)

    assert tables_containing(tenant_a, value) == []


def test_the_story_really_ran_and_kept_masked_copies(tenant_a, login_as, chat_service_as):
    # Guards the test above: nothing was found because it was masked, not because
    # nothing was saved
    ticket = support_story(tenant_a, login_as, chat_service_as)

    history = login_as(tenant_a.owner).get(f"/v1/tickets/{ticket['id']}/events").json()["items"]
    replies = [e["data"]["message"] for e in history if e["type"] == "reply_sent"]
    assert len(replies) == 2
    assert all("<PHONE_NUMBER_1>" in message for message in replies)
    assert tables_containing(tenant_a, "<PHONE_NUMBER_1>")


def test_no_personal_data_or_message_text_in_the_logs(tenant_a, login_as, chat_service_as, logs):
    support_story(tenant_a, login_as, chat_service_as)

    assert logs.lines  # something was logged at all
    for leak in (PHONE, EMAIL, *SECRET_WORDS):
        assert leak not in logs.text, f"{leak!r} is in the logs"


# ---------------------------------------------------------------------
# Passwords, hashes and keys
# ---------------------------------------------------------------------
HASH_MARKERS = ("md5$", "pbkdf2_", "argon2", "bcrypt", "scrypt")


def assert_no_password_material(response, password=PASSWORD):
    body = response.content.decode()
    assert password not in body
    assert '"password"' not in body
    for marker in HASH_MARKERS:
        assert marker not in body


def test_responses_never_contain_passwords_or_hashes(tenant_a, api, login_as):
    owner = login_as(tenant_a.owner)
    viewer = tenant_a.users["viewer"]
    new_user = {"email": "nina@acme.test", "name": "Nina", "role": "agent", "password": PASSWORD}
    register = {
        "company_name": "Initech",
        "name": "Peter",
        "email": "peter@initech.test",
        "password": PASSWORD,
    }

    for response in (
        api.post("/v1/auth/register", register, format="json"),
        api.post("/v1/auth/login", {"email": viewer.email, "password": PASSWORD}, format="json"),
        owner.get("/v1/auth/me"),
        owner.get("/v1/users"),
        owner.get(f"/v1/users/{viewer.id}"),
        owner.post("/v1/users", new_user, format="json"),
        owner.patch(f"/v1/users/{viewer.id}", {"name": "Vik"}, format="json"),
    ):
        assert response.status_code < 300, response.content
        assert_no_password_material(response)


def test_a_failed_login_does_not_echo_or_log_the_password(tenant_a, api, logs):
    wrong = "My-Wrong-Secret-77"

    response = api.post(
        "/v1/auth/login", {"email": tenant_a.owner.email, "password": wrong}, format="json"
    )

    assert response.status_code == 401
    assert wrong not in response.content.decode()
    assert wrong not in logs.text
    # Same answer for a wrong password and an unknown email (no account guessing)
    unknown = api.post(
        "/v1/auth/login", {"email": "nobody@acme.test", "password": wrong}, format="json"
    )
    assert unknown.json()["error"]["message"] == response.json()["error"]["message"]


def test_a_rejected_password_is_not_echoed(api):
    weak = "abc"
    body = {"company_name": "X", "name": "Y", "email": "y@x.test", "password": weak}

    response = api.post("/v1/auth/register", body, format="json")

    assert response.status_code == 400
    assert f'"{weak}"' not in response.content.decode()


def test_tokens_and_keys_are_not_logged(tenant_a, api, login_as, logs):
    login = api.post(
        "/v1/auth/login", {"email": tenant_a.owner.email, "password": PASSWORD}, format="json"
    ).json()
    api.post("/v1/auth/refresh", {"refresh": login["refresh"]}, format="json")
    key = (
        login_as(tenant_a.owner)
        .post("/v1/api-keys", {"type": "secret", "name": "CRM"}, format="json")
        .json()["key"]
    )
    api.credentials(HTTP_X_API_KEY=key)
    api.get("/v1/knowledge-sources")

    for secret in (login["access"], login["refresh"], key):
        assert secret not in logs.text


def test_an_unknown_ticket_and_another_companys_ticket_look_the_same(tenant_a, tenant_b, login_as):
    # A different answer would tell an attacker which IDs exist elsewhere
    theirs = make_ticket(tenant_b)
    client = login_as(tenant_a.owner)

    other = client.get(f"/v1/tickets/{theirs.id}")
    unknown = client.get(f"/v1/tickets/{uuid.uuid4()}")

    assert other.status_code == unknown.status_code == 404
    assert other.json()["error"]["message"] == unknown.json()["error"]["message"]
