"""Raw pages in file storage (B14 - Kiran).

SeaweedFS locally, Amazon S3 in production; both speak the S3 API (boto3).
Layout (one folder per tenant, so deleting a client removes everything at once):

    tenants/{tenant_id}/sources/{source_id}/v{version}/raw/{sha256 of the URL}.html
    tenants/{tenant_id}/sources/{source_id}/v{version}/manifest.json

manifest.json lists every page: URL, final URL, HTTP status, content type, size, key and
fetch time. B16 reads it to know which raw pages to chunk.
Saving a version replaces that version's previous files, so a repeated job is safe.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from collections.abc import Iterable
from datetime import UTC, datetime

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError
from django.conf import settings

from ingestion.extraction.base import ExtractionError
from ingestion.pages import Page

# A prefix that may be deleted: always inside one tenant's folder
_UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
_DELETABLE = re.compile(rf"^tenants/{_UUID}/(.+/)?$")

EXTENSIONS = {
    "text/html": ".html",
    "application/xhtml+xml": ".html",
    "text/plain": ".txt",
    "application/pdf": ".pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
}


def make_s3_client():
    return boto3.client(
        "s3",
        endpoint_url=settings.S3_ENDPOINT_URL,
        aws_access_key_id=settings.S3_ACCESS_KEY_ID,
        aws_secret_access_key=settings.S3_SECRET_ACCESS_KEY,
        region_name=settings.S3_REGION,
        config=Config(
            signature_version="s3v4",
            s3={"addressing_style": "path"},  # SeaweedFS needs path-style URLs
            retries={"max_attempts": 3, "mode": "standard"},
        ),
    )


def tenant_prefix(tenant_id: uuid.UUID) -> str:
    return f"tenants/{uuid.UUID(str(tenant_id))}/"


def source_prefix(tenant_id: uuid.UUID, source_id: uuid.UUID) -> str:
    return f"{tenant_prefix(tenant_id)}sources/{uuid.UUID(str(source_id))}/"


def originals_prefix(tenant_id: uuid.UUID, source_id: uuid.UUID) -> str:
    """Where core-service (B13) stores a source's uploaded files (never deleted by B14/B15)."""
    return f"{source_prefix(tenant_id, source_id)}originals/"


def version_prefix(tenant_id: uuid.UUID, source_id: uuid.UUID, version: int) -> str:
    if not isinstance(version, int) or version < 1:
        raise ValueError("version must be a whole number from 1")
    return f"{source_prefix(tenant_id, source_id)}v{version}/"


def crawl_raw_prefix(tenant_id: uuid.UUID, source_id: uuid.UUID, version: int) -> str:
    """Where one crawl keeps its raw pages and files."""
    return f"{version_prefix(tenant_id, source_id, version)}raw/"


class RawStorage:
    def __init__(self, client=None, bucket: str | None = None):
        self.client = client or make_s3_client()
        self.bucket = bucket or settings.S3_BUCKET

    def save_crawl(
        self,
        tenant_id: uuid.UUID,
        source_id: uuid.UUID,
        version: int,
        start_url: str,
        pages: Iterable[Page],
    ) -> dict:
        """Store the pages and the manifest of one version; returns the manifest."""
        prefix = version_prefix(tenant_id, source_id, version)
        self.delete_prefix(prefix)  # a repeated job starts clean

        entries = []
        for page in pages:
            key = f"{prefix}raw/{_page_name(page)}"
            self.client.put_object(
                Bucket=self.bucket, Key=key, Body=page.body, ContentType=page.content_type
            )
            entries.append(
                {
                    "url": page.url,
                    "final_url": page.final_url,
                    "status_code": page.status_code,
                    "content_type": page.content_type,
                    "size_bytes": len(page.body),
                    "key": key,
                    "fetched_at": page.fetched_at.isoformat(),
                    "rendered": page.rendered,
                }
            )

        manifest = {
            "tenant_id": str(tenant_id),
            "source_id": str(source_id),
            "version": version,
            "start_url": start_url,
            "crawled_at": datetime.now(UTC).isoformat(),
            "page_count": len(entries),
            "pages": entries,
        }
        self.client.put_object(
            Bucket=self.bucket,
            Key=f"{prefix}manifest.json",
            Body=json.dumps(manifest, indent=2).encode(),
            ContentType="application/json",
        )
        return manifest

    def save_extraction(
        self,
        tenant_id: uuid.UUID,
        source_id: uuid.UUID,
        version: int,
        markdown: str,
        report: dict,
    ) -> str:
        """Store a file's extracted text (B15); returns the key of document.md."""
        prefix = version_prefix(tenant_id, source_id, version)
        self.delete_prefix(prefix)  # a repeated job starts clean
        key = f"{prefix}extracted/document.md"
        self.client.put_object(
            Bucket=self.bucket,
            Key=key,
            Body=markdown.encode("utf-8"),
            ContentType="text/markdown; charset=utf-8",
        )
        self.client.put_object(
            Bucket=self.bucket,
            Key=f"{prefix}extracted/extraction.json",
            Body=json.dumps({"document_key": key, **report}, indent=2).encode(),
            ContentType="application/json",
        )
        return key

    def download_file(self, key: str, destination, max_bytes: int) -> None:
        """Copy an uploaded file to a local path; plain errors if missing or too large."""
        try:
            head = self.client.head_object(Bucket=self.bucket, Key=key)
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") in {"404", "NoSuchKey", "NotFound"}:
                raise ExtractionError("The uploaded file could not be found.") from exc
            raise
        if head["ContentLength"] > max_bytes:
            megabytes = max_bytes // (1024 * 1024)
            raise ExtractionError(f"The file is larger than {megabytes} MB.")
        self.client.download_file(self.bucket, key, str(destination))

    def save_file_map(
        self, tenant_id: uuid.UUID, source_id: uuid.UUID, version: int, files: list[dict]
    ) -> None:
        """Which page numbers belong to which website file (0025), for the rich pass."""
        self.client.put_object(
            Bucket=self.bucket,
            Key=f"{version_prefix(tenant_id, source_id, version)}files.json",
            Body=json.dumps({"files": files}, indent=2).encode(),
            ContentType="application/json",
        )

    def read_file_map(self, tenant_id: uuid.UUID, source_id: uuid.UUID, version: int) -> list:
        key = f"{version_prefix(tenant_id, source_id, version)}files.json"
        try:
            body = self.client.get_object(Bucket=self.bucket, Key=key)["Body"].read()
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") in {"404", "NoSuchKey", "NotFound"}:
                return []
            raise
        return json.loads(body)["files"]

    def read_manifest(self, tenant_id: uuid.UUID, source_id: uuid.UUID, version: int) -> dict:
        key = f"{version_prefix(tenant_id, source_id, version)}manifest.json"
        return json.loads(self.client.get_object(Bucket=self.bucket, Key=key)["Body"].read())

    def delete_source(self, tenant_id: uuid.UUID, source_id: uuid.UUID) -> int:
        """Every file of the source, originals too (ingestion.purge_source)."""
        return self.delete_prefix(source_prefix(tenant_id, source_id))

    def delete_derived(self, tenant_id: uuid.UUID, source_id: uuid.UUID) -> int:
        """The files made from the source (crawled pages, extracted text, manifests) but not
        the uploaded originals, so it can be restored (ingestion.delete_source, 0034)."""
        prefix = source_prefix(tenant_id, source_id)
        keep = originals_prefix(tenant_id, source_id)
        if not _DELETABLE.match(prefix):
            raise ValueError("Only folders inside one tenant's folder can be deleted.")
        deleted = 0
        paginator = self.client.get_paginator("list_objects_v2")
        for result in paginator.paginate(Bucket=self.bucket, Prefix=prefix):
            keys = [
                {"Key": item["Key"]}
                for item in result.get("Contents", [])
                if not item["Key"].startswith(keep)
            ]
            if keys:
                self.client.delete_objects(
                    Bucket=self.bucket, Delete={"Objects": keys, "Quiet": True}
                )
                deleted += len(keys)
        return deleted

    def delete_tenant(self, tenant_id: uuid.UUID) -> int:
        return self.delete_prefix(tenant_prefix(tenant_id))

    def delete_prefix(self, prefix: str) -> int:
        """Delete every file under the prefix; returns how many. Nothing there = 0."""
        if not _DELETABLE.match(prefix):
            raise ValueError("Only folders inside one tenant's folder can be deleted.")
        deleted = 0
        paginator = self.client.get_paginator("list_objects_v2")
        for result in paginator.paginate(Bucket=self.bucket, Prefix=prefix):
            keys = [{"Key": item["Key"]} for item in result.get("Contents", [])]
            if keys:  # at most 1000 per page, the same limit as delete_objects
                self.client.delete_objects(
                    Bucket=self.bucket, Delete={"Objects": keys, "Quiet": True}
                )
                deleted += len(keys)
        return deleted


def _page_name(page: Page) -> str:
    digest = hashlib.sha256(page.final_url.encode()).hexdigest()[:32]
    return digest + EXTENSIONS.get(page.content_type, ".bin")
