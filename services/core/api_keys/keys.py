"""Making, hashing and checking API keys (B11).

    sk_ / pk_ + 40 random letters and digits  (about 238 bits of randomness)

Such a key cannot be guessed, so a fast SHA-256 hash is enough to store it safely (slow
hashes like the password hasher are only needed for things people choose themselves).
"""

from __future__ import annotations

import hashlib
import re
import secrets
import string
from urllib.parse import urlsplit

from api_keys.models import ApiKey, ApiKeyDirectory

RANDOM_LENGTH = 40
_ALPHABET = string.ascii_letters + string.digits
_KEY = re.compile(rf"^(sk|pk)_[A-Za-z0-9]{{{RANDOM_LENGTH}}}$")
# A host name: letters, digits, dashes, dots (e.g. shop.example.com, localhost)
_HOST = re.compile(
    r"^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)*$"
)
MAX_DOMAINS = 20


def new_key(key_type: str) -> str:
    random_part = "".join(secrets.choice(_ALPHABET) for _ in range(RANDOM_LENGTH))
    return ApiKey.PREFIX[key_type] + random_part


def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def looks_like_a_key(key: str, key_type: str) -> bool:
    return bool(_KEY.match(key or "")) and key.startswith(ApiKey.PREFIX[key_type])


def create_key(*, tenant, key_type, name, allowed_domains=(), created_by=None):
    """A new key; returns (ApiKey, the full key). The full key is never stored."""
    key = new_key(key_type)
    api_key = ApiKey.objects.create(
        tenant=tenant,
        type=key_type,
        name=name,
        key_hash=hash_key(key),
        last4=key[-4:],
        allowed_domains=list(allowed_domains),
        created_by=created_by,
    )
    ApiKeyDirectory.objects.create(
        key_hash=api_key.key_hash, tenant_id=tenant.id, api_key_id=api_key.id
    )
    return api_key, key


def clean_domains(domains) -> list[str]:
    """'Shop.Example.com ' -> 'shop.example.com'. Raises ValueError for anything that is
    not a plain host (no https://, no paths, no ports, no *.wildcards)."""
    cleaned: list[str] = []
    for domain in domains:
        host = str(domain).strip().lower().rstrip(".")
        if not _HOST.match(host):
            raise ValueError(
                f"'{domain}' is not a host name. Use only the host, e.g. shop.example.com "
                "(no https://, no path, no port, no *)."
            )
        if host not in cleaned:
            cleaned.append(host)
    if len(cleaned) > MAX_DOMAINS:
        raise ValueError(f"At most {MAX_DOMAINS} domains per key.")
    return cleaned


def origin_host(origin: str | None) -> str | None:
    """'https://Shop.Example.com:443' -> 'shop.example.com'; None if missing or invalid."""
    if not origin or origin == "null":
        return None
    try:
        parts = urlsplit(origin)
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return None
    return parts.hostname.lower().rstrip(".")
