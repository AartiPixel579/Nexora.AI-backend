"""Privacy layer 3: replace, mask or remove the personal data that layer 2 found (B17).

Three actions, chosen per type of personal data:

    TOKEN   "call me on 98765 43210"  ->  "call me on <PHONE_NUMBER_1>"
            The same value gets the same token everywhere in the text. The real values
            are returned separately (ProtectedText.tokens), so the token vault (B27) can
            store them; they are never part of the text.
    MASK    "Aadhaar 4991 1866 5246"  ->  "Aadhaar XXXX XXXX 5246"
            For numbers (8+ digits: cards, Aadhaar, accounts, phones) the last 4 digits
            stay visible; everything else (names, emails) is masked completely.
            Spaces and dashes stay, so the shape is still readable.
    REMOVE  "card 4111 1111 1111 1111"  ->  "card [removed]"
"""

from __future__ import annotations

import enum
import re
from collections.abc import Mapping
from dataclasses import dataclass, field

from platform_common.privacy.detect import Finding

REMOVED = "[removed]"
_VISIBLE_AT_END = 4
_MASKABLE = re.compile(r"[A-Za-z0-9]")
_DIGIT = re.compile(r"[0-9]")
_SEPARATORS = re.compile(r"[\s\-.:/]")


class Action(enum.StrEnum):
    TOKEN = "token"
    MASK = "mask"
    REMOVE = "remove"


@dataclass(frozen=True)
class ProtectedText:
    """The safe text and what was found in it.

    `tokens` maps each token to the real value it replaced. It is hidden from repr(),
    so printing or logging this object never shows personal data.
    """

    text: str
    personal_data_types: list[str]
    findings: list[Finding]
    tokens: dict[str, str] = field(default_factory=dict, repr=False)

    @property
    def contains_personal_data(self) -> bool:
        return bool(self.findings)


def anonymize(
    text: str,
    findings: list[Finding],
    *,
    actions: Mapping[str, Action] | None = None,
    default_action: Action = Action.TOKEN,
) -> ProtectedText:
    actions = actions or {}
    tokens: dict[str, str] = {}  # token -> real value
    token_of: dict[tuple[str, str], str] = {}  # (type, normalised value) -> token
    counters: dict[str, int] = {}

    parts: list[str] = []
    position = 0
    for finding in sorted(findings, key=lambda f: f.start):
        value = text[finding.start : finding.end]
        action = Action(actions.get(finding.type, default_action))
        if action is Action.TOKEN:
            key = (finding.type, _normalise(value))
            if key not in token_of:
                counters[finding.type] = counters.get(finding.type, 0) + 1
                token = f"<{finding.type}_{counters[finding.type]}>"
                token_of[key] = token
                tokens[token] = value
            replacement = token_of[key]
        elif action is Action.MASK:
            replacement = mask(value)
        else:
            replacement = REMOVED
        parts.append(text[position : finding.start])
        parts.append(replacement)
        position = finding.end
    parts.append(text[position:])

    return ProtectedText(
        text="".join(parts),
        personal_data_types=sorted({finding.type for finding in findings}),
        findings=list(findings),
        tokens=tokens,
    )


def mask(value: str) -> str:
    """'4991 1866 5246' -> 'XXXX XXXX 5246'; 'Ravi Kumar' -> 'XXXX XXXXX'."""
    maskable = len(_MASKABLE.findall(value))
    is_number = len(_DIGIT.findall(value)) >= 2 * _VISIBLE_AT_END
    keep = _VISIBLE_AT_END if is_number else 0
    to_mask = maskable - keep
    result = []
    for character in value:
        if to_mask > 0 and _MASKABLE.match(character):
            result.append("X")
            to_mask -= 1
        else:
            result.append(character)
    return "".join(result)


def _normalise(value: str) -> str:
    """'98765 43210' and '98765-43210' are the same number; 'Ravi' and 'ravi' the same name."""
    return _SEPARATORS.sub("", value).casefold()
