"""Tests for platform_common.audit: events for core's audit log, sent with retries."""

import json
import threading
import uuid
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from django.test import override_settings

from platform_common import audit
from platform_common.request_id import reset_current_request_id, set_current_request_id
from platform_common.tenancy.service_token import verify_service_token

TENANT = uuid.UUID("11111111-1111-1111-1111-111111111111")
USER = uuid.UUID("33333333-3333-3333-3333-333333333333")


class FakeCore:
    """A tiny HTTP server that answers like core's POST /internal/v1/audit-events."""

    def __init__(self, answers):
        self.answers = list(answers)  # status codes, one per call; the last one repeats
        self.calls = []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                fake.calls.append(
                    {"path": self.path, "token": self.headers.get("X-Service-Token"), "body": body}
                )
                code = fake.answers.pop(0) if len(fake.answers) > 1 else fake.answers[0]
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b"{}")

            def log_message(self, *args):  # keep the test output clean
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def core():
    servers = []

    def start(*answers):
        server = FakeCore(answers or (202,))
        servers.append(server)
        return server

    yield start
    for server in servers:
        server.close()


def _event(action="form_template.archived"):
    return audit.event(
        action,
        actor=audit.user(USER),
        target=("form_template", "abc"),
        metadata={"version": 2},
    )


# ---------------------------------------------------------------- the event


def test_event_has_core_format():
    token = set_current_request_id("req-123")
    try:
        event = _event()
    finally:
        reset_current_request_id(token)
    assert event["action"] == "form_template.archived"
    assert event["actor"] == {"type": "user", "id": str(USER)}
    assert event["target"] == {"type": "form_template", "id": "abc"}
    assert event["metadata"] == {"version": 2}
    assert event["request_id"] == "req-123"
    assert event["occurred_at"].endswith("+00:00")


def test_event_without_target_or_metadata():
    event = audit.event("conversation.viewed", actor=audit.service("chat-service"))
    assert event["target"] is None
    assert event["metadata"] == {}
    assert event["actor"] == {"type": "service", "id": "chat-service"}


def test_actor_helpers():
    assert audit.api_key("k1") == {"type": "api_key", "id": "k1"}
    assert audit.service() == {"type": "service", "id": "core-service"}  # SERVICE_NAME


# ---------------------------------------------------------------- sending


def test_send_posts_to_core_with_a_service_token(core):
    fake = core(202)
    with override_settings(CORE_SERVICE_URL=fake.url):
        assert audit.send(TENANT, _event(), sleep=lambda s: None) is True

    [call] = fake.calls
    assert call["path"] == "/internal/v1/audit-events"
    assert call["body"]["events"][0]["action"] == "form_template.archived"
    identity = verify_service_token(call["token"], audience="core-service")
    assert str(identity.tenant_id) == str(TENANT)


def test_nothing_to_send():
    assert audit.send(TENANT) is True


def test_retries_when_core_is_down_then_succeeds(core):
    fake = core(503, 503, 202)
    waited = []
    with override_settings(CORE_SERVICE_URL=fake.url):
        assert audit.send(TENANT, _event(), sleep=waited.append) is True
    assert len(fake.calls) == 3
    assert waited == [0.5, 1.0]
    # a new token for every try (each token is used once)
    assert len({call["token"] for call in fake.calls}) == 3


def test_gives_up_after_four_tries_and_logs_without_metadata(core, caplog):
    fake = core(503)
    waited = []
    with override_settings(CORE_SERVICE_URL=fake.url):
        assert audit.send(TENANT, _event(), sleep=waited.append) is False
    assert len(fake.calls) == 4
    assert waited == list(audit.PAUSES)
    assert "audit events lost (HTTP 503): form_template.archived abc" in caplog.text
    assert "version" not in caplog.text  # never the metadata


def test_rate_limited_is_retried(core):
    fake = core(429, 202)
    with override_settings(CORE_SERVICE_URL=fake.url):
        assert audit.send(TENANT, _event(), sleep=lambda s: None) is True
    assert len(fake.calls) == 2


def test_a_wrong_request_is_not_retried(core, caplog):
    fake = core(400)
    with override_settings(CORE_SERVICE_URL=fake.url):
        assert audit.send(TENANT, _event(), sleep=lambda s: None) is False
    assert len(fake.calls) == 1
    assert "audit events lost (HTTP 400)" in caplog.text


def test_core_not_reachable(caplog):
    waited = []
    # Nothing listens on port 9 (discard) on the test machine
    with override_settings(CORE_SERVICE_URL="http://127.0.0.1:9", CORE_TIMEOUT_SECONDS=1):
        assert audit.send(TENANT, _event(), sleep=waited.append) is False
    assert len(waited) == 3
    assert "audit events lost" in caplog.text


def test_more_than_100_events_go_in_batches(core):
    fake = core(202)
    events = [_event() for _ in range(audit.MAX_EVENTS + 1)]
    with override_settings(CORE_SERVICE_URL=fake.url):
        assert audit.send(TENANT, *events, sleep=lambda s: None) is True
    assert [len(call["body"]["events"]) for call in fake.calls] == [100, 1]


# ---------------------------------------------------------------- after commit


def test_record_after_commit_waits_for_the_commit(monkeypatch):
    waiting, sent = [], []
    monkeypatch.setattr(
        audit.transaction, "on_commit", lambda func, robust: waiting.append((func, robust))
    )
    monkeypatch.setattr(audit, "send", lambda tenant, *events: sent.append((tenant, events)))

    event = _event()
    audit.record_after_commit(TENANT, event)
    assert sent == []  # nothing before the commit
    [(func, robust)] = waiting
    assert robust is True  # a failing send never breaks the other commit callbacks

    func()  # the commit happened
    assert sent == [(TENANT, (event,))]
