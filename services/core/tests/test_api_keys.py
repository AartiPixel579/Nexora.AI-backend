"""API key management (B11): create, list, change, rotate, revoke - owner and admin only.

Keys are stored hashed and shown once.
"""

import hashlib

import pytest

from api_keys.models import ApiKey, ApiKeyDirectory
from platform_common.tenancy.db import tenant_transaction
from tests.test_api_key_auth import make_key

pytestmark = pytest.mark.django_db

KEYS = "/v1/api-keys"


def error(response) -> dict:
    return response.json()["error"]


def create(client, **body):
    body = {"type": "secret", "name": "Server", **body}
    return client.post(KEYS, body, format="json")


# ---------------------------------------------------------------------
# Create: shown once, stored hashed
# ---------------------------------------------------------------------
def test_create_a_secret_key(tenant_a, login_as):
    response = create(login_as(tenant_a.owner), name="Shop backend")

    assert response.status_code == 201, response.content
    body = response.json()
    key = body["key"]
    assert key.startswith("sk_") and len(key) == 43
    assert body["api_key"]["prefix"] == "sk_"
    assert body["api_key"]["last4"] == key[-4:]
    assert body["api_key"]["name"] == "Shop backend"
    assert body["api_key"]["created_by"]["id"] == str(tenant_a.owner.id)
    assert body["api_key"]["revoked_at"] is None


def test_create_a_publishable_key_with_its_websites(tenant_a, login_as):
    response = create(
        login_as(tenant_a.users["admin"]),
        type="publishable",
        name="Website widget",
        allowed_domains=["Shop.Example.com ", "localhost", "shop.example.com"],
    )

    assert response.status_code == 201, response.content
    body = response.json()
    assert body["key"].startswith("pk_")
    assert body["api_key"]["allowed_domains"] == ["shop.example.com", "localhost"]


def test_only_the_hash_is_stored_never_the_key(tenant_a, login_as):
    key = create(login_as(tenant_a.owner)).json()["key"]
    expected_hash = hashlib.sha256(key.encode()).hexdigest()

    with tenant_transaction(tenant_a.tenant.id):
        row = ApiKey.objects.get()
        stored = [str(value) for value in row.__dict__.values()]
    assert row.key_hash == expected_hash
    assert key not in stored
    assert ApiKeyDirectory.objects.get().key_hash == expected_hash


def test_the_full_key_is_never_shown_again(tenant_a, login_as):
    client = login_as(tenant_a.owner)
    key = create(client).json()["key"]

    listed = client.get(KEYS)

    assert key not in listed.content.decode()
    assert "key" not in listed.json()["items"][0]


def test_every_key_is_different(tenant_a, login_as):
    client = login_as(tenant_a.owner)

    keys = {create(client).json()["key"] for _ in range(5)}

    assert len(keys) == 5


@pytest.mark.parametrize(
    "body",
    [
        {"type": "secret", "name": ""},
        {"type": "other", "name": "x"},
        {"name": "no type"},
        {"type": "secret", "name": "x" * 101},
        {"type": "secret", "name": "x", "allowed_domains": ["shop.example.com"]},
        {"type": "publishable", "name": "x", "allowed_domains": ["https://shop.example.com"]},
        {"type": "publishable", "name": "x", "allowed_domains": ["*.example.com"]},
        {"type": "publishable", "name": "x", "allowed_domains": ["shop.example.com/path"]},
        {"type": "publishable", "name": "x", "allowed_domains": ["shop.example.com:443"]},
        {"type": "publishable", "name": "x", "allowed_domains": "shop.example.com"},
        {
            "type": "publishable",
            "name": "x",
            "allowed_domains": [f"s{i}.example.com" for i in range(21)],
        },
    ],
    ids=[
        "empty name",
        "unknown type",
        "no type",
        "name too long",
        "domains on a secret key",
        "domain with https",
        "wildcard",
        "domain with path",
        "domain with port",
        "domains not a list",
        "too many domains",
    ],
)
def test_create_checks_the_request(tenant_a, login_as, body):
    response = login_as(tenant_a.owner).post(KEYS, body, format="json")

    assert response.status_code == 400
    assert error(response)["code"] == "validation_error"


# ---------------------------------------------------------------------
# List
# ---------------------------------------------------------------------
def test_list_shows_only_this_tenants_active_keys_newest_first(tenant_a, tenant_b, login_as):
    older, _ = make_key(tenant_a, name="Older")
    newer, _ = make_key(tenant_a, "publishable", ["shop.example.com"], name="Newer")
    make_key(tenant_b, name="Not mine")
    revoked, _ = make_key(tenant_a, name="Revoked")
    with tenant_transaction(tenant_a.tenant.id):
        ApiKey.objects.filter(id=revoked.id).update(revoked_at="2026-01-01T00:00:00Z")

    response = login_as(tenant_a.owner).get(KEYS)

    assert response.status_code == 200
    assert [item["name"] for item in response.json()["items"]] == ["Newer", "Older"]
    assert response.json()["total"] == 2


def test_list_can_include_revoked_keys_and_filter_by_type(tenant_a, login_as):
    make_key(tenant_a, name="Server")
    make_key(tenant_a, "publishable", ["shop.example.com"], name="Widget")
    revoked, _ = make_key(tenant_a, name="Old server")
    with tenant_transaction(tenant_a.tenant.id):
        ApiKey.objects.filter(id=revoked.id).update(revoked_at="2026-01-01T00:00:00Z")
    client = login_as(tenant_a.owner)

    everything = client.get(KEYS, {"include_revoked": "true"}).json()["items"]
    secret = client.get(KEYS, {"type": "secret", "include_revoked": "true"}).json()["items"]

    assert len(everything) == 3
    assert sorted(item["name"] for item in secret) == ["Old server", "Server"]


def test_the_response_has_every_field_of_the_contract(tenant_a, login_as):
    make_key(tenant_a)

    item = login_as(tenant_a.owner).get(KEYS).json()["items"][0]

    assert set(item) == {
        "id",
        "type",
        "name",
        "prefix",
        "last4",
        "allowed_domains",
        "created_at",
        "created_by",
        "last_used_at",
        "revoked_at",
        "replaced_by",
    }


# ---------------------------------------------------------------------
# Change
# ---------------------------------------------------------------------
def test_rename_and_change_the_websites(tenant_a, login_as):
    api_key, _ = make_key(tenant_a, "publishable", ["old.example.com"])

    response = login_as(tenant_a.owner).patch(
        f"{KEYS}/{api_key.id}",
        {"name": "New name", "allowed_domains": ["new.example.com"]},
        format="json",
    )

    assert response.status_code == 200, response.content
    assert response.json()["name"] == "New name"
    assert response.json()["allowed_domains"] == ["new.example.com"]


def test_a_secret_key_has_no_websites(tenant_a, login_as):
    api_key, _ = make_key(tenant_a)

    response = login_as(tenant_a.owner).patch(
        f"{KEYS}/{api_key.id}", {"allowed_domains": ["shop.example.com"]}, format="json"
    )

    assert response.status_code == 400


def test_patch_needs_at_least_one_field(tenant_a, login_as):
    api_key, _ = make_key(tenant_a)

    response = login_as(tenant_a.owner).patch(f"{KEYS}/{api_key.id}", {}, format="json")

    assert response.status_code == 400


def test_another_tenants_key_is_not_found(tenant_a, tenant_b, login_as):
    key_of_b, _ = make_key(tenant_b)
    client = login_as(tenant_a.owner)

    for response in (
        client.patch(f"{KEYS}/{key_of_b.id}", {"name": "Mine"}, format="json"),
        client.post(f"{KEYS}/{key_of_b.id}/rotate"),
        client.post(f"{KEYS}/{key_of_b.id}/revoke"),
    ):
        assert response.status_code == 404
    with tenant_transaction(tenant_b.tenant.id):
        assert ApiKey.objects.get(id=key_of_b.id).revoked_at is None


# ---------------------------------------------------------------------
# Rotate and revoke
# ---------------------------------------------------------------------
def test_rotate_gives_a_new_key_and_the_old_one_stops_working(api, tenant_a, login_as):
    old, old_key = make_key(tenant_a, name="Server")
    client = login_as(tenant_a.owner)

    response = client.post(f"{KEYS}/{old.id}/rotate")

    assert response.status_code == 201, response.content
    new_key = response.json()["key"]
    new_id = response.json()["api_key"]["id"]
    assert new_key != old_key
    assert response.json()["api_key"]["name"] == "Server"
    assert api.get("/v1/knowledge-sources", HTTP_X_API_KEY=old_key).status_code == 401
    assert api.get("/v1/knowledge-sources", HTTP_X_API_KEY=new_key).status_code == 200

    old_now = client.get(KEYS, {"include_revoked": "true"}).json()["items"]
    old_row = next(item for item in old_now if item["id"] == str(old.id))
    assert old_row["revoked_at"] is not None
    assert old_row["replaced_by"] == new_id


def test_rotate_keeps_the_websites_of_a_publishable_key(tenant_a, login_as):
    old, _ = make_key(tenant_a, "publishable", ["shop.example.com"])

    response = login_as(tenant_a.owner).post(f"{KEYS}/{old.id}/rotate")

    assert response.json()["api_key"]["allowed_domains"] == ["shop.example.com"]
    assert response.json()["key"].startswith("pk_")


def test_revoke(api, tenant_a, login_as):
    api_key, key = make_key(tenant_a)
    client = login_as(tenant_a.users["admin"])

    response = client.post(f"{KEYS}/{api_key.id}/revoke")

    assert response.status_code == 200
    assert response.json()["revoked_at"] is not None
    assert api.get("/v1/knowledge-sources", HTTP_X_API_KEY=key).status_code == 401


@pytest.mark.parametrize("action", ["revoke", "rotate"])
def test_a_revoked_key_cannot_be_revoked_or_rotated_again(tenant_a, login_as, action):
    api_key, _ = make_key(tenant_a)
    client = login_as(tenant_a.owner)
    client.post(f"{KEYS}/{api_key.id}/revoke")

    response = client.post(f"{KEYS}/{api_key.id}/{action}")

    assert response.status_code == 409
    assert error(response)["code"] == "conflict"


def test_a_revoked_key_cannot_be_changed(tenant_a, login_as):
    api_key, _ = make_key(tenant_a)
    client = login_as(tenant_a.owner)
    client.post(f"{KEYS}/{api_key.id}/revoke")

    response = client.patch(f"{KEYS}/{api_key.id}", {"name": "x"}, format="json")

    assert response.status_code == 409


def test_an_api_key_cannot_manage_api_keys(api, tenant_a):
    _, key = make_key(tenant_a)

    assert api.get(KEYS, HTTP_X_API_KEY=key).status_code == 401
