"""Template documents in file storage (B26): upload links, checks, download links.

SeaweedFS locally, Amazon S3 in production (S3 API, boto3), as core-service does for
knowledge documents. Files never pass through forms-service: the dashboard uploads straight
to storage with a pre-signed URL.

Layout (in the tenant's folder, so deleting a client removes everything at once):

    tenants/{tenant_id}/forms/uploads/{upload_id}/{file_name}
        Where an upload lands. Copied away when a template (version) uses it, then deleted.
        Uploads that are never used are removed by a storage lifecycle rule (deployment).
    tenants/{tenant_id}/forms/templates/{template_id}/v{version}/{file_name}
        The document of each template version. Never changed: submissions of an older
        version are filled with that version's document (B28).
"""

from __future__ import annotations

import logging
import re
import uuid
from dataclasses import dataclass
from pathlib import PurePosixPath, PureWindowsPath

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError
from django.conf import settings

logger = logging.getLogger("form_templates.storage")

PDF = "application/pdf"
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
# Allowed types, their file extension and the first bytes every such file starts with
FILE_TYPES = {
    PDF: (".pdf", b"%PDF-"),
    DOCX: (".docx", b"PK\x03\x04"),  # a .docx is a ZIP file
}

_UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
# Only keys made by upload_key() with a name from safe_file_name()
_UPLOAD_KEY = re.compile(
    rf"^tenants/(?P<tenant>{_UUID})/forms/uploads/{_UUID}/"
    r"(?P<name>[A-Za-z0-9_-][A-Za-z0-9._-]{0,199})$"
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
    """Only for signing links that the browser / Postman will use."""
    return _client(settings.S3_PUBLIC_ENDPOINT_URL)


def safe_file_name(file_name: str, content_type: str) -> str:
    """'C:\\Forms\\KYC form (2026).PDF' -> 'KYC_form_2026.pdf' (safe in a storage key)."""
    extension = FILE_TYPES[content_type][0]
    name = PureWindowsPath(PurePosixPath(file_name).name).name  # drop any folder
    stem = name[: -len(extension)] if name.lower().endswith(extension) else name
    stem = _UNSAFE_CHARACTERS.sub("_", stem).strip("._")[:150] or "document"
    return stem + extension


def upload_key(tenant_id: uuid.UUID, file_name: str) -> str:
    return f"tenants/{tenant_id}/forms/uploads/{uuid.uuid4()}/{file_name}"


def template_key(tenant_id, template_id, version: int, file_name: str) -> str:
    return f"tenants/{tenant_id}/forms/templates/{template_id}/v{version}/{file_name}"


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
        ExpiresIn=settings.FORMS_UPLOAD_URL_SECONDS,
    )


def create_download_url(object_key: str, file_name: str) -> str:
    """A short-lived GET link for the dashboard; the browser saves it under its name."""
    return public_client().generate_presigned_url(
        "get_object",
        Params={
            "Bucket": settings.S3_BUCKET,
            "Key": object_key,
            "ResponseContentDisposition": f'attachment; filename="{file_name}"',
        },
        ExpiresIn=settings.FORMS_DOWNLOAD_URL_SECONDS,
    )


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
        raise UploadProblem("Only PDF and Word (.docx) documents can be used.")
    size_bytes = head["ContentLength"]
    if size_bytes > settings.FORMS_MAX_UPLOAD_BYTES:
        raise UploadProblem("The file is too large.")

    signature = FILE_TYPES[content_type][1]
    first_bytes = client.get_object(
        Bucket=settings.S3_BUCKET, Key=object_key, Range=f"bytes=0-{len(signature) - 1}"
    )["Body"].read()
    if first_bytes != signature:
        raise UploadProblem("The file is not a valid PDF or Word document.")

    return UploadedFile(object_key, match["name"], content_type, size_bytes)


def store_for_version(upload: UploadedFile, tenant_id, template_id, version: int) -> str:
    """Copy the upload to the template version's folder; returns the new key."""
    key = template_key(tenant_id, template_id, version, upload.file_name)
    storage_client().copy_object(
        Bucket=settings.S3_BUCKET,
        Key=key,
        CopySource={"Bucket": settings.S3_BUCKET, "Key": upload.object_key},
    )
    return key


def template_prefix(tenant_id, template_id) -> str:
    """The folder with every version's document of one template."""
    return f"tenants/{tenant_id}/forms/templates/{template_id}/"


def delete_folder(prefix: str) -> bool:
    """Remove every file under `prefix`; True when nothing is left. A failure is logged and
    the files are removed later by `manage.py delete_leftover_template_files`."""
    client = storage_client()
    try:
        paginator = client.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=settings.S3_BUCKET, Prefix=prefix):
            keys = [{"Key": item["Key"]} for item in page.get("Contents", [])]
            if keys:
                client.delete_objects(Bucket=settings.S3_BUCKET, Delete={"Objects": keys})
        return True
    except Exception:
        logger.exception("Could not delete the files under %s (retried later)", prefix)
        return False


def delete_object(object_key: str) -> None:
    """Remove a file after the database saved; a failure is only logged (the lifecycle rule
    removes leftovers)."""
    try:
        storage_client().delete_object(Bucket=settings.S3_BUCKET, Key=object_key)
    except Exception:
        logger.exception("Could not delete %s", object_key)
