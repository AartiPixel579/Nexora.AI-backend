"""The widget's conversation token (chat.yaml: X-Conversation-Token, JWT, 24 hours).

Returned when a conversation is created with a publishable key; the widget sends it on every
later call, so a visitor can only use their own conversation. Signed with this service's own
secret (a key derived from DJANGO_SECRET_KEY): only chat-service creates and checks it.
"""

from __future__ import annotations

import hashlib
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

import jwt
from django.conf import settings

ALGORITHM = "HS256"
TYPE = "conversation"
AUDIENCE = "chat-service"


def _signing_key() -> bytes:
    """32 bytes derived from this service's secret, used for nothing else."""
    return hashlib.sha256(f"conversation-token:{settings.SECRET_KEY}".encode()).digest()


class TokenInvalid(Exception):
    pass


@dataclass(frozen=True)
class ConversationClaims:
    conversation_id: uuid.UUID
    tenant_id: uuid.UUID
    api_key_id: uuid.UUID


def create(conversation_id, tenant_id, api_key_id) -> tuple[str, datetime]:
    now = int(time.time())
    expires = now + settings.CONVERSATION_TOKEN_HOURS * 3600
    claims = {
        "typ": TYPE,
        "aud": AUDIENCE,
        "sub": str(conversation_id),
        "tenant_id": str(tenant_id),
        "api_key_id": str(api_key_id),
        "iat": now,
        "exp": expires,
        "jti": str(uuid.uuid4()),
    }
    token = jwt.encode(claims, _signing_key(), algorithm=ALGORITHM)
    return token, datetime.fromtimestamp(expires, tz=UTC)


def check(token: str | None) -> ConversationClaims:
    if not token:
        raise TokenInvalid("Conversation token is missing.")
    try:
        claims = jwt.decode(
            token,
            _signing_key(),
            algorithms=[ALGORITHM],
            audience=AUDIENCE,
            options={"require": ["typ", "sub", "tenant_id", "api_key_id", "exp"]},
        )
        if claims["typ"] != TYPE:
            raise TokenInvalid("Not a conversation token.")
        return ConversationClaims(
            conversation_id=uuid.UUID(claims["sub"]),
            tenant_id=uuid.UUID(claims["tenant_id"]),
            api_key_id=uuid.UUID(claims["api_key_id"]),
        )
    except (jwt.InvalidTokenError, ValueError, KeyError) as exc:
        raise TokenInvalid("Conversation token is invalid or expired.") from exc
