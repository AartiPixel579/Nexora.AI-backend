"""Texts in the ticket history go through the privacy layers before saving (B17).

Agent replies, resolve notes and reopen reasons may contain an end user's personal
data (a phone number, an Aadhaar number). The real reply is still delivered to the
user; only the copy kept in core's ticket history is protected:
"Call 98765 43210" is stored as "Call <PHONE_NUMBER_1>".
"""

from __future__ import annotations

from platform_common.privacy import protect


def safe_text(text: str | None) -> str | None:
    """The text with personal data replaced by placeholders (None stays None)."""
    if not text:
        return text
    return protect(text).text
