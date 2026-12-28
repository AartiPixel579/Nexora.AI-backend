"""Tenant settings and branding (B12).

"Done when": settings can be changed and rolled back; chat-service can fetch them with a
service token (the service side is in test_tenant_settings_internal.py).
"""

import pytest

from platform_common.tenancy.db import tenant_transaction
from tenant_settings import services
from tenant_settings.models import TenantSettingsVersion

pytestmark = pytest.mark.django_db

SETTINGS = "/v1/tenant/settings"
VERSIONS = "/v1/tenant/settings/versions"


def error(response) -> dict:
    return response.json()["error"]


def change(client, expected_version=1, **fields):
    return client.patch(SETTINGS, {"expected_version": expected_version, **fields}, format="json")


# ---------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------
def test_a_new_company_starts_with_version_1_and_defaults(tenant_a, login_as):
    response = login_as(tenant_a.users["viewer"]).get(SETTINGS)

    assert response.status_code == 200, response.content
    body = response.json()
    assert body["version"] == 1
    assert body["display_name"] == "Acme"
    assert body["chatbot_name"] == "Assistant"
    assert body["welcome_message"] == "Hi! How can I help you today?"
    assert body["languages"] == ["en", "hi", "de", "es", "fr"]  # all five (0030 update)
    assert body["default_language"] == "en"
    assert body["enabled_features"] == {
        "voice": False,
        "forms": False,
        "human_handoff": False,
        "learning": False,
    }
    assert body["crawl"] == {"max_pages": 200, "max_depth": 10}
    assert body["show_sources"] is False
    assert body["logo_url"] is None
    assert body["updated_by"] is None


def test_the_response_has_every_field_of_the_contract(tenant_a, login_as):
    body = login_as(tenant_a.owner).get(SETTINGS).json()

    assert set(body) == {
        "version",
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
        "crawl",
        "show_sources",
        "updated_at",
        "updated_by",
    }


def test_registering_creates_version_1(api):
    response = api.post(
        "/v1/auth/register",
        {
            "company_name": "Initech",
            "name": "Peter Owner",
            "email": "peter@initech.test",
            "password": "Blue-Kettle-Sings-42",
        },
        format="json",
    )
    tenant_id = response.json()["tenant"]["id"]

    with tenant_transaction(tenant_id):
        row = TenantSettingsVersion.objects.get()
    assert row.version == 1
    assert row.settings["display_name"] == "Initech"


def test_each_company_sees_only_its_own_settings(tenant_a, tenant_b, login_as):
    change(login_as(tenant_b.owner), chatbot_name="Globex Bot")

    mine = login_as(tenant_a.owner).get(SETTINGS).json()
    versions = login_as(tenant_a.owner).get(VERSIONS).json()

    assert mine["chatbot_name"] == "Assistant"
    assert mine["version"] == 1
    assert versions["total"] == 1


# ---------------------------------------------------------------------
# Changing: every change is a new version
# ---------------------------------------------------------------------
def test_a_change_creates_a_new_version(tenant_a, login_as):
    client = login_as(tenant_a.users["admin"])

    response = change(
        client,
        chatbot_name="Acme Helper",
        welcome_message="Welcome to Acme!",
        tagline="We fix things",
        colors={
            "primary": "#112233",
            "secondary": "#445566",
            "background": "#FFFFFF",
            "text": "#000000",
        },
        languages=["en", "HI", "de"],
        default_language="hi",
        enabled_features={"voice": True, "forms": False, "human_handoff": True, "learning": False},
        change_note="Spring branding",
    )

    assert response.status_code == 200, response.content
    body = response.json()
    assert body["version"] == 2
    assert body["chatbot_name"] == "Acme Helper"
    assert body["languages"] == ["en", "hi", "de"]
    assert body["default_language"] == "hi"
    assert body["enabled_features"]["voice"] is True
    assert body["crawl"] == {"max_pages": 200, "max_depth": 10}  # not sent -> unchanged
    assert body["updated_by"]["id"] == str(tenant_a.users["admin"].id)
    assert body["display_name"] == "Acme"  # not sent -> unchanged


def test_an_outdated_expected_version_is_refused(tenant_a, login_as):
    first_admin = login_as(tenant_a.owner)
    second_admin = login_as(tenant_a.users["admin"])
    change(first_admin, 1, chatbot_name="From admin 1")

    response = change(second_admin, 1, chatbot_name="From admin 2")

    assert response.status_code == 409
    assert error(response)["code"] == "conflict"
    assert first_admin.get(SETTINGS).json()["chatbot_name"] == "From admin 1"


def test_the_default_language_must_be_one_of_the_languages(tenant_a, login_as):
    client = login_as(tenant_a.owner)
    assert change(client, languages=["en"]).status_code == 200  # version 2: English only

    only_default = change(client, 2, default_language="hi")
    removing_it = change(client, 2, languages=["hi"])

    assert only_default.status_code == 400
    assert removing_it.status_code == 400
    assert client.get(SETTINGS).json()["version"] == 2


@pytest.mark.parametrize(
    "fields",
    [
        {},
        {"chatbot_name": ""},
        {"chatbot_name": "x" * 101},
        {"display_name": "x" * 201},
        {"welcome_message": "x" * 1001},
        {
            "colors": {
                "primary": "red",
                "secondary": "#000000",
                "background": "#FFFFFF",
                "text": "#000000",
            }
        },
        {"colors": {"primary": "#000000"}},
        {"languages": []},
        {"languages": ["english"]},
        {"languages": ["en", "ta"]},
        {"languages": ["en-IN"]},
        {"default_language": "pt"},
        {"enabled_features": {"voice": True}},
        {"crawl": {"max_pages": 1001, "max_depth": 5}},
        {"crawl": {"max_pages": 0, "max_depth": 5}},
        {"crawl": {"max_pages": 10, "max_depth": 0}},
        {"crawl": {"max_pages": 10, "max_depth": 1}},
        {"crawl": {"max_pages": 10, "max_depth": 11}},
    ],
    ids=[
        "nothing to change",
        "empty chatbot name",
        "chatbot name too long",
        "display name too long",
        "welcome too long",
        "colour not hex",
        "colours incomplete",
        "no languages",
        "not a language code",
        "tamil is not supported (0030)",
        "regional codes are not supported",
        "default not supported",
        "features incomplete",
        "too many pages",
        "no pages",
        "depth zero",
        "depth 1 (min 2)",
        "depth 11 (max 10)",
    ],
)
def test_changes_are_checked(tenant_a, login_as, fields):
    response = change(login_as(tenant_a.owner), **fields)

    assert response.status_code == 400
    assert error(response)["code"] == "validation_error"


def test_expected_version_is_required(tenant_a, login_as):
    response = login_as(tenant_a.owner).patch(SETTINGS, {"chatbot_name": "x"}, format="json")

    assert response.status_code == 400


# ---------------------------------------------------------------------
# History and rollback
# ---------------------------------------------------------------------
def test_versions_are_listed_newest_first(tenant_a, login_as):
    client = login_as(tenant_a.owner)
    change(client, 1, chatbot_name="Two", change_note="second")
    change(client, 2, chatbot_name="Three")

    body = client.get(VERSIONS).json()

    assert [item["version"] for item in body["items"]] == [3, 2, 1]
    assert body["items"][1]["change_note"] == "second"
    assert body["items"][0]["created_by"]["id"] == str(tenant_a.owner.id)
    assert body["total"] == 3


def test_one_version_has_its_full_snapshot(tenant_a, login_as):
    client = login_as(tenant_a.owner)
    change(client, 1, chatbot_name="Two")
    change(client, 2, chatbot_name="Three")

    body = client.get(f"{VERSIONS}/2").json()

    assert body["version"] == 2
    assert body["settings"]["chatbot_name"] == "Two"
    assert body["settings"]["version"] == 2


def test_using_an_older_version_makes_it_live_without_a_new_version(tenant_a, login_as):
    client = login_as(tenant_a.owner)
    change(client, 1, chatbot_name="Good name", welcome_message="Good welcome")
    change(client, 2, chatbot_name="Mistake", welcome_message="Oops")

    response = client.post(f"{VERSIONS}/2/rollback")

    assert response.status_code == 200, response.content
    assert response.json()["version"] == 2  # version 2 is live again, no version 4
    assert response.json()["chatbot_name"] == "Good name"
    assert response.json()["welcome_message"] == "Good welcome"
    assert client.get(VERSIONS).json()["total"] == 3  # nothing added, nothing deleted
    live = client.get(SETTINGS).json()
    assert (live["version"], live["chatbot_name"]) == (2, "Good name")


def test_a_newer_version_can_be_made_live_again(tenant_a, login_as):
    client = login_as(tenant_a.owner)
    change(client, 1, chatbot_name="Two")
    change(client, 2, chatbot_name="Three")
    client.post(f"{VERSIONS}/1/rollback")

    response = client.post(f"{VERSIONS}/3/rollback")

    assert response.json()["version"] == 3
    assert client.get(SETTINGS).json()["chatbot_name"] == "Three"


def test_a_change_after_going_back_starts_from_the_live_version(tenant_a, login_as):
    client = login_as(tenant_a.owner)
    change(client, 1, chatbot_name="Good name", tagline="Kept")
    change(client, 2, chatbot_name="Mistake", tagline="Wrong")
    client.post(f"{VERSIONS}/2/rollback")

    stale = change(client, 3, chatbot_name="X")  # the newest is not live any more
    saved = change(client, 2, welcome_message="Hello again")

    assert stale.status_code == 409
    assert saved.status_code == 200, saved.content
    body = saved.json()
    assert body["version"] == 4  # numbered after the newest
    assert (body["chatbot_name"], body["tagline"]) == ("Good name", "Kept")  # from version 2
    assert client.get(SETTINGS).json()["version"] == 4


def test_chat_and_widget_get_the_live_version(tenant_a, login_as):
    client = login_as(tenant_a.owner)
    change(client, 1, chatbot_name="Old")
    change(client, 2, chatbot_name="New")

    client.post(f"{VERSIONS}/2/rollback")

    with tenant_transaction(tenant_a.tenant.id):
        assert services.current(tenant_a.tenant).settings["chatbot_name"] == "Old"


def test_rolling_back_to_a_version_that_does_not_exist_is_404(tenant_a, login_as):
    client = login_as(tenant_a.owner)

    assert client.post(f"{VERSIONS}/7/rollback").status_code == 404
    assert client.get(f"{VERSIONS}/7").status_code == 404
    assert client.get(SETTINGS).json()["version"] == 1


def test_another_companys_versions_are_not_found(tenant_a, tenant_b, login_as):
    change(login_as(tenant_b.owner), 1, chatbot_name="Globex 2")

    client = login_as(tenant_a.owner)

    assert client.get(f"{VERSIONS}/2").status_code == 404
    assert client.post(f"{VERSIONS}/2/rollback").status_code == 404


# ---------------------------------------------------------------------
# Website reading limits (crawl): the owner only, depth 2-10, pages 1-1000 (0025)
# ---------------------------------------------------------------------
@pytest.mark.parametrize(
    "limits", [{"max_pages": 1, "max_depth": 2}, {"max_pages": 1000, "max_depth": 10}]
)
def test_the_owner_sets_the_website_reading_limits(tenant_a, login_as, limits):
    response = change(login_as(tenant_a.owner), crawl=limits)

    assert response.status_code == 200, response.content
    assert response.json()["crawl"] == limits


def test_an_admin_cannot_change_the_website_reading_limits(tenant_a, login_as):
    admin = login_as(tenant_a.users["admin"])

    response = change(admin, chatbot_name="New", crawl={"max_pages": 10, "max_depth": 3})

    assert response.status_code == 403
    assert error(response)["code"] == "permission_denied"
    body = admin.get(SETTINGS).json()
    assert body["version"] == 1  # nothing saved, not even the name
    assert body["chatbot_name"] == "Assistant"
    # without crawl the admin's change works as before
    assert change(admin, chatbot_name="New").status_code == 200


def test_an_older_version_brings_its_crawl_limits_back(tenant_a, login_as):
    # Who may switch to a version with other limits is decided later (0025 / 0011 update)
    owner = login_as(tenant_a.owner)
    change(owner, 1, chatbot_name="Old name")  # v2: crawl 200/10
    change(owner, 2, chatbot_name="New name", crawl={"max_pages": 30, "max_depth": 3})  # v3

    by_admin = login_as(tenant_a.users["admin"]).post(f"{VERSIONS}/2/rollback")

    assert by_admin.status_code == 200
    assert by_admin.json()["chatbot_name"] == "Old name"
    assert by_admin.json()["crawl"] == {"max_pages": 200, "max_depth": 10}


@pytest.mark.parametrize(
    ("stored", "shown"),
    [
        ({"max_pages": 200, "max_depth": 1}, {"max_pages": 200, "max_depth": 2}),
        ({"max_pages": 200, "max_depth": 20}, {"max_pages": 200, "max_depth": 10}),
        ({"max_pages": 5000, "max_depth": 5}, {"max_pages": 1000, "max_depth": 5}),
    ],
)
def test_values_saved_before_0025_are_moved_into_the_range(tenant_a, login_as, stored, shown):
    client = login_as(tenant_a.owner)
    client.get(SETTINGS)  # creates version 1
    with tenant_transaction(tenant_a.tenant.id):
        row = TenantSettingsVersion.objects.get(tenant=tenant_a.tenant, version=1)
        row.settings = {**row.settings, "crawl": stored}
        row.save(update_fields=["settings"])

    assert client.get(SETTINGS).json()["crawl"] == shown
    # the next change saves them inside the range
    assert change(client, 1, chatbot_name="x").json()["crawl"] == shown


# ---------------------------------------------------------------------
# Languages (decision 0030): only en, hi, de, es, fr
# ---------------------------------------------------------------------
def test_all_five_languages_can_be_chosen(tenant_a, login_as):
    response = change(
        login_as(tenant_a.owner), languages=["en", "hi", "de", "es", "fr"], default_language="fr"
    )

    assert response.status_code == 200, response.content
    assert response.json()["languages"] == ["en", "hi", "de", "es", "fr"]
    assert response.json()["default_language"] == "fr"


def test_an_unsupported_language_is_refused_with_the_list(tenant_a, login_as):
    response = change(login_as(tenant_a.owner), languages=["en", "ta"])

    message = error(response)["details"]["languages"]["1"][0]
    assert "'ta' is not supported" in message
    assert "hi (Hindi)" in message


@pytest.mark.parametrize(
    ("stored_languages", "stored_default", "languages", "default"),
    [
        (["en", "ta", "hi"], "ta", ["en", "hi"], "en"),
        (["en-IN", "hi-IN"], "hi-IN", ["en", "hi"], "hi"),
        (["ta", "bn"], "ta", ["en"], "en"),
        (["fr", "pt-BR"], "fr", ["fr"], "fr"),
    ],
    ids=["tamil dropped", "regions become the language", "nothing left -> english", "kept"],
)
def test_languages_saved_before_0030_are_fixed_when_read(
    tenant_a, login_as, stored_languages, stored_default, languages, default
):
    client = login_as(tenant_a.owner)
    client.get(SETTINGS)  # creates version 1
    with tenant_transaction(tenant_a.tenant.id):
        row = TenantSettingsVersion.objects.get(tenant=tenant_a.tenant, version=1)
        row.settings = {
            **row.settings,
            "languages": stored_languages,
            "default_language": stored_default,
        }
        row.save(update_fields=["settings"])

    body = client.get(SETTINGS).json()
    assert (body["languages"], body["default_language"]) == (languages, default)
    # chat and the widget get the same; the next change saves them fixed
    with tenant_transaction(tenant_a.tenant.id):
        internal = services.current(tenant_a.tenant).settings
    assert (internal["languages"], internal["default_language"]) == (languages, default)
    saved = change(client, 1, chatbot_name="x").json()
    assert (saved["languages"], saved["default_language"]) == (languages, default)


# ---------------------------------------------------------------------
# Sources in the chat (decision 0032): show_sources, off by default, the owner only
# ---------------------------------------------------------------------
def test_the_owner_switches_the_sources_on_and_off(tenant_a, login_as):
    owner = login_as(tenant_a.owner)

    on = change(owner, 1, show_sources=True)
    assert on.status_code == 200, on.content
    assert on.json()["show_sources"] is True
    assert on.json()["version"] == 2

    off = change(owner, 2, show_sources=False)
    assert off.json()["show_sources"] is False


def test_an_admin_cannot_switch_the_sources(tenant_a, login_as):
    admin = login_as(tenant_a.users["admin"])

    response = change(admin, chatbot_name="New", show_sources=True)

    assert response.status_code == 403
    assert error(response)["code"] == "permission_denied"
    body = admin.get(SETTINGS).json()
    assert body["version"] == 1  # nothing saved, not even the name
    assert body["show_sources"] is False
    # without show_sources the admin's change works and keeps the owner's choice
    assert change(admin, chatbot_name="New").json()["show_sources"] is False


def test_other_changes_keep_the_owners_choice(tenant_a, login_as):
    owner = login_as(tenant_a.owner)
    change(owner, 1, show_sources=True)

    assert change(login_as(tenant_a.users["admin"]), 2, chatbot_name="x").json()["show_sources"]


@pytest.mark.parametrize("value", [None, "yes", 1, []])
def test_show_sources_must_be_true_or_false(tenant_a, login_as, value):
    response = change(login_as(tenant_a.owner), show_sources=value)

    assert response.status_code == 400
    assert login_as(tenant_a.owner).get(SETTINGS).json()["show_sources"] is False


@pytest.mark.parametrize("stored", ["missing", None, "true", 1])
def test_versions_saved_before_0032_show_the_sources_as_off(tenant_a, login_as, stored):
    client = login_as(tenant_a.owner)
    client.get(SETTINGS)  # creates version 1
    with tenant_transaction(tenant_a.tenant.id):
        row = TenantSettingsVersion.objects.get(tenant=tenant_a.tenant, version=1)
        snapshot = {k: v for k, v in row.settings.items() if k != "show_sources"}
        if stored != "missing":
            snapshot["show_sources"] = stored
        row.settings = snapshot
        row.save(update_fields=["settings"])

    assert client.get(SETTINGS).json()["show_sources"] is False
    with tenant_transaction(tenant_a.tenant.id):
        assert services.current(tenant_a.tenant).settings["show_sources"] is False


def test_an_older_version_brings_its_sources_choice_back(tenant_a, login_as):
    owner = login_as(tenant_a.owner)
    change(owner, 1, chatbot_name="Old name")  # v2: sources off
    change(owner, 2, show_sources=True)  # v3

    back = owner.post(f"{VERSIONS}/2/rollback")

    assert back.status_code == 200
    assert back.json()["show_sources"] is False


def test_a_form_change_without_show_sources_does_not_touch_it(tenant_a, login_as):
    # Form data: DRF would read the missing switch as "false" (and refuse admins)
    owner = login_as(tenant_a.owner)
    change(owner, 1, show_sources=True)
    admin = login_as(tenant_a.users["admin"])

    response = admin.patch(SETTINGS, {"expected_version": 2, "chatbot_name": "Ava"})

    assert response.status_code == 200, response.content
    assert response.json()["show_sources"] is True


def test_an_old_version_saved_before_newer_settings_can_be_viewed(tenant_a, login_as):
    # A version saved before show_sources and crawl existed must still open ("View"),
    # shown with the values those settings had then (not a server error)
    owner = login_as(tenant_a.owner)
    change(owner, 1, chatbot_name="Old name")  # v2
    with tenant_transaction(tenant_a.tenant.id):
        row = TenantSettingsVersion.objects.get(tenant=tenant_a.tenant, version=2)
        row.settings = {k: v for k, v in row.settings.items() if k not in ("show_sources", "crawl")}
        row.save(update_fields=["settings"])

    response = owner.get(f"{VERSIONS}/2")

    assert response.status_code == 200, response.content
    shown = response.json()["settings"]
    assert shown["chatbot_name"] == "Old name"
    assert shown["show_sources"] is False
    assert shown["crawl"] == {"max_pages": 200, "max_depth": 10}


# ---------------------------------------------------------------------
# Suggested questions under the welcome message (decision 0036)
# ---------------------------------------------------------------------
def test_suggested_questions_start_empty_and_are_saved_as_a_new_version(tenant_a, login_as):
    client = login_as(tenant_a.owner)
    assert client.get(SETTINGS).json()["suggested_questions"] == []

    response = change(client, suggested_questions=["  What does it cost? ", "Do you ship to Pune?"])

    assert response.status_code == 200, response.content
    body = response.json()
    assert body["version"] == 2
    assert body["suggested_questions"] == ["What does it cost?", "Do you ship to Pune?"]
    assert client.get(f"{VERSIONS}/1").json()["settings"]["suggested_questions"] == []


def test_an_empty_list_removes_them(tenant_a, login_as):
    client = login_as(tenant_a.owner)
    change(client, 1, suggested_questions=["Pricing?"])

    body = change(client, 2, suggested_questions=[]).json()

    assert body["suggested_questions"] == []


@pytest.mark.parametrize(
    "questions",
    [
        ["One?", "Two?", "Three?", "Four?"],  # more than 3
        ["Pricing?", "pricing?"],  # the same twice (ignoring case)
        ["   "],  # empty after trimming
        ["x" * 101],  # too long
        "Pricing?",  # not a list
    ],
)
def test_suggested_questions_are_checked(tenant_a, login_as, questions):
    response = change(login_as(tenant_a.owner), suggested_questions=questions)

    assert response.status_code == 400
    assert "suggested_questions" in error(response)["details"]


def test_making_an_older_version_live_brings_its_questions_back(tenant_a, login_as):
    client = login_as(tenant_a.owner)
    change(client, 1, suggested_questions=["Old question?"])
    change(client, 2, suggested_questions=["New question?"])

    response = client.post(f"{VERSIONS}/2/rollback", {}, format="json")

    assert response.status_code == 200, response.content
    assert client.get(SETTINGS).json()["suggested_questions"] == ["Old question?"]


def test_versions_from_before_the_field_show_none(tenant_a, login_as):
    with tenant_transaction(tenant_a.tenant.id):
        snapshot = services.defaults(tenant_a.tenant)
        del snapshot["suggested_questions"]
        TenantSettingsVersion.objects.create(
            tenant=tenant_a.tenant, version=1, settings=snapshot, is_live=True
        )

    assert login_as(tenant_a.owner).get(SETTINGS).json()["suggested_questions"] == []
