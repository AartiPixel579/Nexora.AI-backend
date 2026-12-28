"""B12 "Done when", second half: chat-service can fetch the settings with a service token.
Plus the widget's public config (publishable key + allowed website), and the crawl
limits the ingestion worker now gets from the settings.
"""

import pytest
from django.core.cache import cache
from django.db import connection
from django.test.utils import CaptureQueriesContext

from platform_common.tenancy.db import tenant_transaction
from tenant_settings import services
from tests.conftest import make_source
from tests.test_api_key_auth import make_key

pytestmark = pytest.mark.django_db

INTERNAL = "/internal/v1/tenant/settings"
WIDGET = "/v1/widget/config"


@pytest.fixture(autouse=True)
def empty_cache():
    cache.clear()
    yield
    cache.clear()


def change(client, expected_version=1, **fields):
    return client.patch(
        "/v1/tenant/settings", {"expected_version": expected_version, **fields}, format="json"
    )


# ---------------------------------------------------------------------
# Other services (service token)
# ---------------------------------------------------------------------
def test_chat_service_fetches_the_settings_of_the_tokens_tenant(
    tenant_a, tenant_b, worker_as, login_as
):
    change(login_as(tenant_a.owner), chatbot_name="Acme Bot")

    response = worker_as(tenant_a, service="chat-service").get(INTERNAL)

    assert response.status_code == 200, response.content
    assert response.json()["chatbot_name"] == "Acme Bot"
    assert response.json()["version"] == 2
    other = worker_as(tenant_b, service="chat-service").get(INTERNAL).json()
    assert other["chatbot_name"] == "Assistant"


def test_chat_service_gets_the_owners_sources_choice(
    tenant_a, worker_as, login_as, django_capture_on_commit_callbacks
):
    chat = worker_as(tenant_a, service="chat-service")
    assert chat.get(INTERNAL).json()["show_sources"] is False  # default, now cached

    with django_capture_on_commit_callbacks(execute=True):
        change(login_as(tenant_a.owner), show_sources=True)

    assert chat.get(INTERNAL).json()["show_sources"] is True  # the cache was cleared


def test_the_widget_config_does_not_show_the_sources_setting(tenant_a, api):
    _, key = make_key(tenant_a, "publishable", ["shop.example.com"])
    response = api.get(WIDGET, HTTP_X_PUBLISHABLE_KEY=key, HTTP_ORIGIN="https://shop.example.com")
    assert response.status_code == 200, response.content
    assert "show_sources" not in response.json()


@pytest.mark.parametrize(
    "service", ["chat-service", "voice-service", "forms-service", "ingestion-worker"]
)
def test_every_service_may_read_them(tenant_a, worker_as, service):
    assert worker_as(tenant_a, service=service).get(INTERNAL).status_code == 200


def test_without_a_service_token_it_is_401(api, login_as, tenant_a):
    assert api.get(INTERNAL).status_code == 401
    assert login_as(tenant_a.owner).get(INTERNAL).status_code == 401


def test_a_token_without_a_tenant_is_refused(worker_as):
    assert worker_as(None, service="chat-service").get(INTERNAL).status_code == 403


def settings_queries(queries) -> list[str]:
    return [query["sql"] for query in queries if "tenant_settings_versions" in query["sql"]]


def test_the_answer_is_cached(tenant_a, worker_as):
    chat = worker_as(tenant_a, service="chat-service")
    with CaptureQueriesContext(connection) as first:
        chat.get(INTERNAL)  # reads the database, fills the cache

    with CaptureQueriesContext(connection) as second:
        response = chat.get(INTERNAL)

    assert response.status_code == 200
    assert settings_queries(first.captured_queries)
    assert settings_queries(second.captured_queries) == []  # from Redis


def test_a_change_clears_the_cache_at_once(
    tenant_a, worker_as, login_as, django_capture_on_commit_callbacks
):
    chat = worker_as(tenant_a, service="chat-service")
    assert chat.get(INTERNAL).json()["version"] == 1  # now cached

    with django_capture_on_commit_callbacks(execute=True):
        change(login_as(tenant_a.owner), chatbot_name="New name")

    response = chat.get(INTERNAL).json()
    assert response["version"] == 2
    assert response["chatbot_name"] == "New name"


def test_a_rollback_clears_the_cache_too(
    tenant_a, worker_as, login_as, django_capture_on_commit_callbacks
):
    owner = login_as(tenant_a.owner)
    chat = worker_as(tenant_a, service="chat-service")
    change(owner, chatbot_name="Two")
    assert chat.get(INTERNAL).json()["version"] == 2

    with django_capture_on_commit_callbacks(execute=True):
        owner.post("/v1/tenant/settings/versions/1/rollback")

    assert chat.get(INTERNAL).json()["chatbot_name"] == "Assistant"


def test_if_the_cache_is_down_the_settings_still_come_from_the_database(
    tenant_a, worker_as, monkeypatch
):
    def broken(*args, **kwargs):
        raise ConnectionError("Redis is down")

    monkeypatch.setattr(services.cache, "get", broken)
    monkeypatch.setattr(services.cache, "set", broken)

    response = worker_as(tenant_a, service="chat-service").get(INTERNAL)

    assert response.status_code == 200
    assert response.json()["version"] == 1


def test_the_worker_gets_the_companys_crawl_limits(tenant_a, worker_as, login_as):
    change(login_as(tenant_a.owner), crawl={"max_pages": 50, "max_depth": 3})
    source = make_source(tenant_a, status="approved")

    body = worker_as(tenant_a).get(f"/internal/v1/knowledge-sources/{source.id}").json()

    assert body["crawl"] == {"max_pages": 50, "max_depth": 3, "website_file_pages": 20}


@pytest.mark.parametrize(
    ("plan", "pages"),
    [("free", 20), ("starter", 100), ("pro", 300), ("enterprise", 500), ("gold", 20)],
)
def test_the_worker_gets_the_plans_pages_per_website_file(tenant_a, worker_as, plan, pages):
    with tenant_transaction(tenant_a.tenant.id):
        tenant_a.tenant.plan = plan  # "gold" is not a plan: the free value
        tenant_a.tenant.save(update_fields=["plan"])
    source = make_source(tenant_a, status="approved")

    body = worker_as(tenant_a).get(f"/internal/v1/knowledge-sources/{source.id}").json()

    assert body["crawl"]["website_file_pages"] == pages


# ---------------------------------------------------------------------
# The website widget (publishable key + allowed website)
# ---------------------------------------------------------------------
def test_the_widget_gets_the_public_part_only(api, tenant_a, login_as):
    change(
        login_as(tenant_a.owner),
        chatbot_name="Acme Bot",
        tagline="Here to help",
        suggested_questions=["What does it cost?"],
    )
    _, key = make_key(tenant_a, "publishable", ["shop.example.com"])

    response = api.get(WIDGET, HTTP_X_PUBLISHABLE_KEY=key, HTTP_ORIGIN="https://shop.example.com")

    assert response.status_code == 200, response.content
    body = response.json()
    assert body["chatbot_name"] == "Acme Bot"
    assert body["tagline"] == "Here to help"
    assert body["suggested_questions"] == ["What does it cost?"]  # decision 0036
    assert set(body) == {
        "display_name",
        "logo_url",
        "avatar",
        "colors",
        "chatbot_name",
        "welcome_message",
        "tagline",
        "suggested_questions",
        "languages",
        "default_language",
        "enabled_features",
        "allowed_domains",
    }  # no version, crawl limits or who changed what
    assert body["allowed_domains"] == ["shop.example.com"]


def test_the_widget_on_another_website_is_refused(api, tenant_a):
    _, key = make_key(tenant_a, "publishable", ["shop.example.com"])

    response = api.get(WIDGET, HTTP_X_PUBLISHABLE_KEY=key, HTTP_ORIGIN="https://evil.example.com")

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "permission_denied"


def test_our_chat_page_may_load_any_companys_widget(api, tenant_a, settings):
    """The chat link and the bubble run on our widget app: companies need not list it."""
    settings.CHAT_PAGE_HOSTS = ["nexora-widget.example"]
    _, key = make_key(tenant_a, "publishable", ["shop.example.com"])

    ours = api.get(WIDGET, HTTP_X_PUBLISHABLE_KEY=key, HTTP_ORIGIN="https://nexora-widget.example")
    other = api.get(WIDGET, HTTP_X_PUBLISHABLE_KEY=key, HTTP_ORIGIN="https://evil.example.com")

    assert ours.status_code == 200, ours.content
    assert ours.json()["allowed_domains"] == ["shop.example.com"]  # where the bubble may show
    assert other.status_code == 403


def test_the_widget_needs_a_publishable_key(api, tenant_a, login_as):
    _, secret = make_key(tenant_a)

    assert api.get(WIDGET).status_code == 401
    assert api.get(WIDGET, HTTP_X_API_KEY=secret).status_code == 401
    assert login_as(tenant_a.owner).get(WIDGET).status_code == 401
