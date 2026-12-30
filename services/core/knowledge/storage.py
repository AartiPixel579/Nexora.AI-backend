"""Documents in file storage (B13): upload links, checks, download links.

SeaweedFS locally, Amazon S3 in production; both speak the S3 API (boto3).
Files never pass through core-service: the client uploads straight to storage with a
pre-signed URL, and the worker downloads with one.

Layout (one folder per tenant, so deleting a client removes everything at once;
the same tenants/... layout as the worker's raw pages, B14):

    tenants/{tenant_id}/uploads/{upload_id}/{file_name}
        Where an upload lands. Moved away when a source (or new version) is created.
        Uploads that are never used are removed by a storage lifecycle rule (deployment).
    tenants/{tenant_id}/sources/{source_id}/originals/v{version}/{file_name}
        The document of each version. Deleted with the source by the worker
        (ingestion.delete_source deletes everything under sources/{source_id}/).
"""

from __future__ import annotations

import logging
import re
import uuid
from dataclasses import dataclass
from pathlib import PurePosixPath, PureWindowsPath
from urllib.parse import quote

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError
from django.conf import settings

logger = logging.getLogger("knowledge.storage")

PDF = "application/pdf"
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
CSV = "text/csv"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
PNG = "image/png"
JPEG = "image/jpeg"
WEBP = "image/webp"
# Allowed types, their file extension and the first bytes every such file starts with.
# Tables and pictures: decision 0041. CSV is plain text (no fixed start; see _looks_like).
FILE_TYPES = {
    PDF: (".pdf", b"%PDF-"),
    DOCX: (".docx", b"PK\x03\x04"),  # a .docx is a ZIP file
    CSV: (".csv", b""),
    XLSX: (".xlsx", b"PK\x03\x04"),  # so is an .xlsx
    PNG: (".png", b"\x89PNG\r\n\x1a\n"),
    JPEG: (".jpg", b"\xff\xd8\xff"),
    WEBP: (".webp", b"RIFF"),  # + "WEBP" at bytes 8-11
}
IMAGE_TYPES = {PNG, JPEG, WEBP}
OTHER_EXTENSIONS = {JPEG: (".jpeg",)}  # also kept as the extension (".jpeg" -> ".jpg")
FIRST_BYTES = 4096  # read to check the type

_UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
# Only keys made by upload_key() with a name from safe_file_name()
_UPLOAD_KEY = re.compile(
    rf"^tenants/(?P<tenant>{_UUID})/uploads/{_UUID}/(?P<name>[A-Za-z0-9_-][A-Za-z0-9._-]{{0,199}})$"
)
_UNSAFE_CHARACTERS = re.compile(r"[^A-Za-z0-9._-]+")


class UploadProblem(Exception):
    """The upload cannot be used. The message is written for the client."""


@dataclass(frozen=True)
class UploadedFile:
    object_key: str
    file_name: str
    content_type: str
    size_bytes: int


def _client(endpoint_url: str | None):
    return boto3.client(
        "s3",
        endpoint_url=endpoint_url,
        aws_access_key_id=settings.S3_ACCESS_KEY_ID,
        aws_secret_access_key=settings.S3_SECRET_ACCESS_KEY,
        region_name=settings.S3_REGION,
        config=Config(
            signature_version="s3v4",
            s3={"addressing_style": "path"},  # SeaweedFS needs path-style URLs
            retries={"max_attempts": 3, "mode": "standard"},
        ),
    )


def storage_client():
    """For this service's own calls (inside Docker)."""
    return _client(settings.S3_ENDPOINT_URL)


def public_client():
    """Only for signing upload links that Postman / the browser will use."""
    return _client(settings.S3_PUBLIC_ENDPOINT_URL)


# ---------------------------------------------------------------------
# Names and keys
# ---------------------------------------------------------------------
def safe_file_name(file_name: str, content_type: str) -> str:
    """'C:\\Docs\\Price list (2026).PDF' -> 'Price_list_2026.pdf' (safe in a storage key)."""
    extension = FILE_TYPES[content_type][0]
    name = PureWindowsPath(PurePosixPath(file_name).name).name  # drop any folder
    stem = name
    for known in (extension, *OTHER_EXTENSIONS.get(content_type, ())):
        if name.lower().endswith(known):
            stem = name[: -len(known)]
            break
    stem = _UNSAFE_CHARACTERS.sub("_", stem).strip("._")[:150] or "document"
    return stem + extension


def upload_key(tenant_id: uuid.UUID, file_name: str) -> str:
    return f"tenants/{tenant_id}/uploads/{uuid.uuid4()}/{file_name}"


def original_key(tenant_id: uuid.UUID, source_id: uuid.UUID, version: int, file_name: str) -> str:
    return f"tenants/{tenant_id}/sources/{source_id}/originals/v{version}/{file_name}"


# ---------------------------------------------------------------------
# Links
# ---------------------------------------------------------------------
def create_upload_url(object_key: str, content_type: str, size_bytes: int) -> str:
    """A PUT link that only accepts exactly this content type and size."""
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


def create_download_url(object_key: str) -> str:
    """A short-lived GET link for the ingestion worker (inside Docker)."""
    return storage_client().generate_presigned_url(
        "get_object",
        Params={"Bucket": settings.S3_BUCKET, "Key": object_key},
        ExpiresIn=settings.KNOWLEDGE_DOWNLOAD_URL_SECONDS,
    )


def create_preview_url(object_key: str, file_name: str | None, content_type: str | None) -> str:
    """A short-lived GET link for a person in the dashboard (signed for the browser).

    The dashboard reads the file and shows it on screen (PDF, Word, Excel, text, images);
    for types a browser cannot show, the same link downloads it. Works for
    KNOWLEDGE_PREVIEW_URL_SECONDS only.
    """
    name = file_name or "document"
    return public_client().generate_presigned_url(
        "get_object",
        Params={
            "Bucket": settings.S3_BUCKET,
            "Key": object_key,
            "ResponseContentType": content_type or "application/octet-stream",
            # Never shown as a web page on the storage address (an uploaded .html or .svg
            # could carry a script): the dashboard draws the file itself
            "ResponseContentDisposition": f"attachment; filename*=UTF-8''{quote(name)}",
        },
        ExpiresIn=settings.KNOWLEDGE_PREVIEW_URL_SECONDS,
    )


def create_image_url(object_key: str, content_type: str) -> str:
    """A short-lived GET link to a picture shown to a visitor in the chat (decision 0041).
    Only PNG, JPEG and WebP (checked at upload), shown in an <img>: no script can run."""
    return public_client().generate_presigned_url(
        "get_object",
        Params={
            "Bucket": settings.S3_BUCKET,
            "Key": object_key,
            "ResponseContentType": content_type,
            "ResponseContentDisposition": "inline",
        },
        ExpiresIn=settings.KNOWLEDGE_IMAGE_URL_SECONDS,
    )


# ---------------------------------------------------------------------
# Using an upload
# ---------------------------------------------------------------------
def check_upload(tenant_id: uuid.UUID, object_key: str) -> UploadedFile:
    """Is this the current tenant's upload, really there, allowed and not too big?"""
    match = _UPLOAD_KEY.match(object_key or "")
    if match is None or match["tenant"] != str(tenant_id):
        # Another tenant's key gets the same answer as a made-up key
        raise UploadProblem("This upload does not exist.")

    client = storage_client()
    try:
        head = client.head_object(Bucket=settings.S3_BUCKET, Key=object_key)
    except ClientError as exc:
        if exc.response["Error"]["Code"] in ("404", "NoSuchKey", "NotFound"):
            raise UploadProblem(
                "The file was not uploaded (or the upload link expired). Please upload it again."
            ) from exc
        raise

    content_type = head.get("ContentType", "")
    if content_type not in FILE_TYPES:
        raise UploadProblem(
            "Only PDF, Word (.docx), Excel (.xlsx), CSV and pictures (PNG, JPG, WebP) can be added."
        )
    size_bytes = head["ContentLength"]
    if size_bytes > max_upload_bytes(content_type):
        raise UploadProblem("The file is too large.")

    first_bytes = client.get_object(
        Bucket=settings.S3_BUCKET, Key=object_key, Range=f"bytes=0-{FIRST_BYTES - 1}"
    )["Body"].read()
    if not _looks_like(first_bytes, content_type):
        raise UploadProblem("The file's content does not match its type.")

    return UploadedFile(
        object_key=object_key,
        file_name=match["name"],
        content_type=content_type,
        size_bytes=size_bytes,
    )


def max_upload_bytes(content_type: str) -> int:
    """Pictures are sent to the AI reader in one piece: a smaller limit (0041)."""
    if content_type in IMAGE_TYPES:
        return min(settings.KNOWLEDGE_MAX_IMAGE_BYTES, settings.KNOWLEDGE_MAX_UPLOAD_BYTES)
    return settings.KNOWLEDGE_MAX_UPLOAD_BYTES


def _looks_like(first_bytes: bytes, content_type: str) -> bool:
    if content_type == CSV:
        return b"\x00" not in first_bytes  # text, not a binary file named .csv
    if content_type == WEBP and first_bytes[8:12] != b"WEBP":
        return False
    return first_bytes.startswith(FILE_TYPES[content_type][1])


def store_original(upload: UploadedFile, tenant_id, source_id, version: int) -> str:
    """Copy the upload to the source's folder for this version; returns the new key."""
    key = original_key(tenant_id, source_id, version, upload.file_name)
    storage_client().copy_object(
        Bucket=settings.S3_BUCKET,
        Key=key,
        CopySource={"Bucket": settings.S3_BUCKET, "Key": upload.object_key},
    )
    return key


def delete_upload(object_key: str) -> None:
    """Remove a used upload. Runs after the database saved; a failure is only logged
    (the lifecycle rule removes leftovers)."""
    try:
        storage_client().delete_object(Bucket=settings.S3_BUCKET, Key=object_key)
    except Exception:
        logger.exception("Could not delete the used upload %s", object_key)


def original_exists(object_key: str | None) -> bool:
    """Is this stored file still there (an older version's original)?"""
    if not object_key:
        return False
    try:
        storage_client().head_object(Bucket=settings.S3_BUCKET, Key=object_key)
    except ClientError:
        return False
    return True
