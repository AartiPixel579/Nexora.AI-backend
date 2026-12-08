"""The company logo in file storage (B12). Same safe pattern as documents (B13):

1. POST /v1/tenant/logo-upload-url -> a PUT link that only accepts the announced type and
   size (max 2 MB, PNG / JPEG / SVG), for tenants/{tenant_id}/branding/logo-{id}.{ext}
2. PATCH /v1/tenant/settings {logo_object_key} -> checked here before it is saved
3. logo_url in responses = a short-lived download link (1 hour)

Old logos are kept: older settings versions (rollback!) still point to them.

SVG files can contain scripts. We refuse SVGs with scripts or event handlers, and the
download link tells the browser to download an SVG instead of opening it as a page.
(Shown inside <img>, which never runs scripts, it still displays normally.)
"""

from __future__ import annotations

import re
import uuid

from botocore.exceptions import ClientError
from django.conf import settings

from knowledge.storage import public_client, storage_client

MAX_BYTES = 2 * 1024 * 1024
URL_SECONDS = 60 * 60
PNG, JPEG, SVG = "image/png", "image/jpeg", "image/svg+xml"
EXTENSIONS = {PNG: "png", JPEG: "jpg", SVG: "svg"}

_UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
_LOGO_KEY = re.compile(
    rf"^tenants/(?P<tenant>{_UUID})/branding/logo-{_UUID}\.(?P<extension>png|jpg|svg)$"
)
_DANGEROUS_SVG = re.compile(
    rb"(?i)<\s*script|<\s*foreignobject|\son[a-z]+\s*=|javascript:|<\s*iframe|<\s*embed"
)


class LogoProblem(Exception):
    """The logo cannot be used. The message is written for the client."""


def logo_key(tenant_id, content_type: str) -> str:
    return f"tenants/{tenant_id}/branding/logo-{uuid.uuid4()}.{EXTENSIONS[content_type]}"


def create_upload_url(object_key: str, content_type: str, size_bytes: int) -> str:
    return public_client().generate_presigned_url(
        "put_object",
        Params={
            "Bucket": settings.S3_BUCKET,
            "Key": object_key,
            "ContentType": content_type,
            "ContentLength": size_bytes,
        },
        ExpiresIn=settings.KNOWLEDGE_UPLOAD_URL_SECONDS,
    )


def logo_url(object_key: str | None) -> str | None:
    """A 1-hour link for browsers; SVGs are served as a download (see module docstring)."""
    if not object_key:
        return None
    params = {"Bucket": settings.S3_BUCKET, "Key": object_key}
    if object_key.endswith(".svg"):
        params["ResponseContentDisposition"] = "attachment"
    return public_client().generate_presigned_url(
        "get_object", Params=params, ExpiresIn=URL_SECONDS
    )


def check_logo(tenant_id, object_key: str) -> None:
    """Is this the tenant's own uploaded logo, of an allowed type and size, and safe?"""
    match = _LOGO_KEY.match(object_key or "")
    if match is None or match["tenant"] != str(tenant_id):
        raise LogoProblem("This logo upload does not exist.")

    client = storage_client()
    try:
        head = client.head_object(Bucket=settings.S3_BUCKET, Key=object_key)
    except ClientError as exc:
        if exc.response["Error"]["Code"] in ("404", "NoSuchKey", "NotFound"):
            raise LogoProblem(
                "The logo was not uploaded (or the upload link expired). Please upload it again."
            ) from exc
        raise

    content_type = head.get("ContentType", "")
    if EXTENSIONS.get(content_type) != match["extension"]:
        raise LogoProblem("Only PNG, JPEG and SVG logos are allowed.")
    if head["ContentLength"] > MAX_BYTES:
        raise LogoProblem("The logo is too large (at most 2 MB).")

    body = client.get_object(Bucket=settings.S3_BUCKET, Key=object_key)["Body"].read()
    if not _looks_like(content_type, body):
        raise LogoProblem("The file is not a valid PNG, JPEG or SVG image.")
    if content_type == SVG and _DANGEROUS_SVG.search(body):
        raise LogoProblem("SVG logos must not contain scripts or event handlers.")


def _looks_like(content_type: str, body: bytes) -> bool:
    if content_type == PNG:
        return body.startswith(b"\x89PNG\r\n\x1a\n")
    if content_type == JPEG:
        return body.startswith(b"\xff\xd8\xff")
    start = body.lstrip(b"\xef\xbb\xbf \t\r\n")[:1024].lower()
    return (start.startswith(b"<?xml") or start.startswith(b"<svg")) and b"<svg" in body.lower()
