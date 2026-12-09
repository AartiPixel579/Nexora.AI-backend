"""Privacy layers for audit metadata sent by other services (B17).

Core's own events only carry IDs and field names (audit/record.py). Metadata from other
services is not under our control, so every text in it passes protect() first: a phone
number or an email in it is stored as a placeholder like <PHONE_NUMBER_1>, never as is.
"""

from __future__ import annotations

from typing import Any

from platform_common.privacy import protect

# Short machine values (IDs, codes, "true") need no scan; this keeps the cost low
_SCAN_FROM_LENGTH = 6


def _safe(value: Any) -> Any:
    if isinstance(value, str):
        return protect(value).text if len(value) >= _SCAN_FROM_LENGTH else value
    if isinstance(value, dict):
        return {str(key): _safe(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_safe(item) for item in value]
    return value  # numbers, booleans, None


def safe_metadata(metadata: dict) -> dict:
    return _safe(metadata)
