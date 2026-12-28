"""The company logo (B12): upload link, checks, and the short-lived logo_url.

Files go to the real file storage (SeaweedFS); the `files` fixture removes them again.
"""

import pytest
from django.conf import settings

from tenant_settings import logo

pytestmark = pytest.mark.django_db

PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
JPEG_BYTES = b"\xff\xd8\xff\xe0" + b"\x00" * 32
SVG_BYTES = b'<?xml version="1.0"?><svg xmlns="http://www.w3.org/2000/svg"><rect/></svg>'


def put_logo(files, tenant, body, content_type, extension=None):
    """What a finished upload leaves behind in storage."""
    files.tenants.add(tenant.tenant.id)
    key = logo.logo_key(tenant.tenant.id, content_type)
    if extension:
        key = key.rsplit(".", 1)[0] + "." + extension
    files.client.put_object(Bucket=settings.S3_BUCKET, Key=key, Body=body, ContentType=content_type)
    return key


def set_logo(client, key, expected_version=1):
    return client.patch(
        "/v1/tenant/settings",
        {"expected_version": expected_version, "logo_object_key": key},
        format="json",
    )


def test_the_upload_link_is_in_the_companys_own_folder(tenant_a, login_as):
    response = login_as(tenant_a.owner).post(
        "/v1/tenant/logo-upload-url",
        {"content_type": "image/png", "size_bytes": 1000},
        format="json",
    )

    assert response.status_code == 200, response.content
    body = response.json()
    assert body["object_key"].startswith(f"tenants/{tenant_a.tenant.id}/branding/logo-")
    assert body["object_key"].endswith(".png")
    assert body["upload_url"].startswith(settings.S3_PUBLIC_ENDPOINT_URL)


def test_the_upload_link_only_accepts_the_announced_size_and_type(tenant_a, login_as, files):
    link = (
        login_as(tenant_a.owner)
        .post(
            "/v1/tenant/logo-upload-url",
            {"content_type": "image/png", "size_bytes": len(PNG_BYTES)},
            format="json",
        )
        .json()
    )
    files.tenants.add(tenant_a.tenant.id)

    assert files.put_with_upload_url(link["upload_url"], PNG_BYTES, "image/png") == 200
    assert files.put_with_upload_url(link["upload_url"], PNG_BYTES + b"x", "image/png") == 403


@pytest.mark.parametrize(
    "body",
    [
        {"content_type": "image/gif", "size_bytes": 100},
        {"content_type": "image/png", "size_bytes": 2 * 1024 * 1024 + 1},
        {"content_type": "image/png", "size_bytes": 0},
    ],
    ids=["gif", "too large", "empty"],
)
def test_the_upload_link_request_is_checked(tenant_a, login_as, body):
    response = login_as(tenant_a.owner).post("/v1/tenant/logo-upload-url", body, format="json")

    assert response.status_code == 400


@pytest.mark.parametrize(
    ("body", "content_type"),
    [(PNG_BYTES, "image/png"), (JPEG_BYTES, "image/jpeg"), (SVG_BYTES, "image/svg+xml")],
    ids=["png", "jpeg", "svg"],
)
def test_set_a_logo_and_get_a_working_link(tenant_a, login_as, files, body, content_type):
    key = put_logo(files, tenant_a, body, content_type)

    response = set_logo(login_as(tenant_a.owner), key)

    assert response.status_code == 200, response.content
    logo_url = response.json()["logo_url"]
    assert logo_url.startswith(settings.S3_PUBLIC_ENDPOINT_URL)
    assert "X-Amz-Expires=3600" in logo_url
    if content_type == "image/svg+xml":
        assert "response-content-disposition=attachment" in logo_url


def test_removing_the_logo(tenant_a, login_as, files):
    client = login_as(tenant_a.owner)
    set_logo(client, put_logo(files, tenant_a, PNG_BYTES, "image/png"))

    response = set_logo(client, None, expected_version=2)

    assert response.json()["logo_url"] is None


def test_rollback_brings_the_old_logo_back(tenant_a, login_as, files):
    client = login_as(tenant_a.owner)
    first = put_logo(files, tenant_a, PNG_BYTES, "image/png")
    set_logo(client, first)
    set_logo(client, put_logo(files, tenant_a, JPEG_BYTES, "image/jpeg"), expected_version=2)

    response = client.post("/v1/tenant/settings/versions/2/rollback")

    assert first in response.json()["logo_url"]


@pytest.mark.parametrize(
    "svg",
    [
        b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>',
        b'<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)"><rect/></svg>',
        b'<svg xmlns="http://www.w3.org/2000/svg"><a href="javascript:alert(1)"><rect/></a></svg>',
        b'<svg xmlns="http://www.w3.org/2000/svg"><foreignObject><p>x</p></foreignObject></svg>',
    ],
    ids=["script", "event handler", "javascript link", "foreignObject"],
)
def test_svg_logos_with_scripts_are_refused(tenant_a, login_as, files, svg):
    key = put_logo(files, tenant_a, svg, "image/svg+xml")

    response = set_logo(login_as(tenant_a.owner), key)

    assert response.status_code == 400
    assert "scripts" in response.json()["error"]["details"]["logo_object_key"][0]


def test_a_file_that_is_not_really_an_image_is_refused(tenant_a, login_as, files):
    key = put_logo(files, tenant_a, b"<html>not a png</html>", "image/png")

    response = set_logo(login_as(tenant_a.owner), key)

    assert response.status_code == 400


def test_a_type_that_does_not_match_the_name_is_refused(tenant_a, login_as, files):
    key = put_logo(files, tenant_a, PNG_BYTES, "image/jpeg", extension="png")

    assert set_logo(login_as(tenant_a.owner), key).status_code == 400


def test_another_companys_logo_cannot_be_used(tenant_a, tenant_b, login_as, files):
    key_of_b = put_logo(files, tenant_b, PNG_BYTES, "image/png")

    response = set_logo(login_as(tenant_a.owner), key_of_b)

    assert response.status_code == 400
    assert response.json()["error"]["details"]["logo_object_key"] == [
        "This logo upload does not exist."
    ]


def test_a_logo_that_was_never_uploaded_is_refused(tenant_a, login_as):
    key = logo.logo_key(tenant_a.tenant.id, "image/png")

    assert set_logo(login_as(tenant_a.owner), key).status_code == 400


def test_a_too_large_logo_is_refused(tenant_a, login_as, files, monkeypatch):
    monkeypatch.setattr(logo, "MAX_BYTES", 10)
    key = put_logo(files, tenant_a, PNG_BYTES, "image/png")

    assert set_logo(login_as(tenant_a.owner), key).status_code == 400


# ---------------------------------------------------------------------
# Decision 0039: the Nexora.ai mascot or the uploaded picture
# ---------------------------------------------------------------------
WIDGET = "/v1/widget/config"


def widget_config(api, tenant):
    from tests.test_api_key_auth import make_key

    _, key = make_key(tenant, "publishable", ["shop.example.com"])
    return api.get(
        WIDGET, HTTP_X_PUBLISHABLE_KEY=key, HTTP_ORIGIN="https://shop.example.com"
    ).json()


def choose(client, avatar, expected_version):
    return client.patch(
        "/v1/tenant/settings",
        {"expected_version": expected_version, "avatar": avatar},
        format="json",
    )


def test_a_new_company_shows_the_mascot(tenant_a, login_as):
    body = login_as(tenant_a.owner).get("/v1/tenant/settings").json()

    assert body["avatar"] == "mascot"
    assert body["logo_url"] is None


def test_the_picture_cannot_be_chosen_without_one(tenant_a, login_as):
    response = choose(login_as(tenant_a.owner), "logo", 1)

    assert response.status_code == 400
    assert response.json()["error"]["details"]["avatar"] == ["Upload a picture first."]


def test_uploading_a_picture_uses_it(tenant_a, login_as, files, api):
    client = login_as(tenant_a.owner)

    body = set_logo(client, put_logo(files, tenant_a, PNG_BYTES, "image/png")).json()

    assert body["avatar"] == "logo"
    config = widget_config(api, tenant_a)
    assert config["avatar"] == "logo"
    assert config["logo_url"].startswith(settings.S3_PUBLIC_ENDPOINT_URL)


def test_the_mascot_keeps_the_picture_for_later(tenant_a, login_as, files, api):
    client = login_as(tenant_a.owner)
    set_logo(client, put_logo(files, tenant_a, PNG_BYTES, "image/png"))

    mascot = choose(client, "mascot", 2).json()

    assert mascot["avatar"] == "mascot"
    assert mascot["logo_url"] is not None  # the dashboard still has the picture
    config = widget_config(api, tenant_a)
    assert config["avatar"] == "mascot"
    assert config["logo_url"] is None  # the widget shows the mascot

    back = choose(client, "logo", 3)  # no new upload needed
    assert back.status_code == 200, back.content
    assert back.json()["avatar"] == "logo"


def test_removing_the_picture_shows_the_mascot_again(tenant_a, login_as, files):
    client = login_as(tenant_a.owner)
    set_logo(client, put_logo(files, tenant_a, PNG_BYTES, "image/png"))

    body = set_logo(client, None, expected_version=2).json()

    assert body["avatar"] == "mascot"


@pytest.mark.parametrize(
    ("logo_key", "shown"), [("tenants/x/branding/logo.png", "logo"), (None, "mascot")]
)
def test_versions_from_before_the_choice(logo_key, shown):
    from tenant_settings.services import avatar_of

    assert avatar_of({"logo_object_key": logo_key}) == shown
    assert avatar_of({"logo_object_key": None, "avatar": "logo"}) == "mascot"
