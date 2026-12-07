"""Our own checks for personal data that Presidio does not find well (B17 - Aarti).

Privacy layer 2 uses these next to Presidio's own recognizers (detect.py):

    IN_PAN           Indian PAN card number, e.g. ABCPK1234F (strict format)
    IN_AADHAAR       12 digits right after the word "Aadhaar", even with a typo (see below)
    IN_BANK_ACCOUNT  9-18 digits, only right after words like "account" / "a/c"
    IN_IFSC          Indian bank branch code, e.g. SBIN0001234
    IN_UPI_ID        UPI payment address, e.g. ravi@okhdfc (no dot after the @)
    PHONE_NUMBER     Indian numbers in any format; other countries' numbers when written
                     internationally (+44 ..., +1 ...); all validated
    EMAIL_ADDRESS    Presidio's check, but offline (see OfflineEmailRecognizer)

Aadhaar also uses Presidio's own InAadhaarRecognizer (12 digits + Verhoeff checksum, set
up in detect.py) for numbers without the word "Aadhaar". Every check is a pattern plus a
validation or a keyword, so random numbers or words are not reported.
"""

from __future__ import annotations

import re

import tldextract
from presidio_analyzer import (
    EntityRecognizer,
    LocalRecognizer,
    Pattern,
    PatternRecognizer,
    RecognizerResult,
)
from presidio_analyzer.predefined_recognizers import EmailRecognizer, PhoneRecognizer

LANGUAGE = "en"

# A PAN's 4th letter is the holder type: P person, C company, H family (HUF), F firm,
# A association, T trust, B body of individuals, L local authority, J juridical, G government
_PAN = r"\b[A-Z]{3}[PCHFATBLJG][A-Z][0-9]{4}[A-Z]\b"
_IFSC = r"\b[A-Z]{4}0[A-Z0-9]{6}\b"
# name@bank, where "bank" has no dot (that would be an email address)
_UPI = r"(?<![\w.@-])[A-Za-z0-9][A-Za-z0-9._-]{1,255}@[A-Za-z][A-Za-z0-9]{1,63}\b(?![.@\w-])"
# "Aadhaar 4991 1866 5246", "my aadhar no is 4991-1866-5246" - the digits are the match
_AADHAAR_AFTER_WORD = re.compile(
    r"(?i)\b(?:aadhaar|aadhar|uidai|uid)\s*(?:card\s*)?(?:number|num|no\.?|#)?\s*"
    r"(?:is\s+)?[:\-]?\s*(?P<number>\d{4}[ -]?\d{4}[ -]?\d{4})\b"
)
# "account no: 1234...", "a/c 1234...", "my account number is 1234..." - the digits match
_BANK_ACCOUNT = re.compile(
    r"(?i)\b(?:bank\s+)?(?:account|acct|a/c|ac)\.?\s*(?:number|num|no\.?|#)?\s*"
    r"(?:is\s+)?[:\-]?\s*(?P<number>\d(?:[ -]?\d){8,17})\b"
)


class InPanRecognizer(PatternRecognizer):
    def __init__(self):
        super().__init__(
            supported_entity="IN_PAN",
            name="NexoraInPanRecognizer",
            patterns=[Pattern("PAN", _PAN, 0.85)],
            context=["pan", "permanent account number", "income tax"],
            supported_language=LANGUAGE,
        )


class InIfscRecognizer(PatternRecognizer):
    def __init__(self):
        super().__init__(
            supported_entity="IN_IFSC",
            name="NexoraInIfscRecognizer",
            patterns=[Pattern("IFSC", _IFSC, 0.85)],
            context=["ifsc", "branch", "bank"],
            supported_language=LANGUAGE,
        )


class InUpiRecognizer(PatternRecognizer):
    def __init__(self):
        super().__init__(
            supported_entity="IN_UPI_ID",
            name="NexoraInUpiRecognizer",
            patterns=[Pattern("UPI ID", _UPI, 0.7)],
            context=["upi", "gpay", "phonepe", "paytm", "vpa"],
            supported_language=LANGUAGE,
        )


class _AfterKeywordRecognizer(LocalRecognizer):
    """A number that counts only right after a keyword; only the number is reported."""

    ENTITY = ""
    PATTERN: re.Pattern = re.compile("")
    SCORE = 0.85

    def __init__(self):
        super().__init__(
            supported_entities=[self.ENTITY],
            name=f"Nexora{type(self).__name__}",
            supported_language=LANGUAGE,
        )

    def load(self) -> None:
        pass

    def analyze(self, text, entities, nlp_artifacts=None):
        return [
            RecognizerResult(
                entity_type=self.ENTITY,
                start=match.start("number"),
                end=match.end("number"),
                score=self.SCORE,
            )
            for match in self.PATTERN.finditer(text)
        ]


class InBankAccountRecognizer(_AfterKeywordRecognizer):
    """Account numbers have no fixed format, so only numbers right after an
    "account" word count (a bare long number could be anything, e.g. an order ID)."""

    ENTITY = "IN_BANK_ACCOUNT"
    PATTERN = _BANK_ACCOUNT


class InAadhaarAfterWordRecognizer(_AfterKeywordRecognizer):
    """After the word "Aadhaar", 12 digits are protected even if the checksum fails:
    a mistyped Aadhaar is still almost the real one."""

    ENTITY = "IN_AADHAAR"
    PATTERN = _AADHAAR_AFTER_WORD


class IndiaFirstPhoneRecognizer(PhoneRecognizer):
    """Presidio's phone check (Google's phonenumbers library: only real, valid numbers).

    Region "IN": Indian numbers in any format (98765 43210, 098765 43210, 022-2345 6789),
    plus every country's number written internationally (+44 20 ..., +1 415 ...).
    Other countries' national formats are not tried: e.g. German rules would accept
    "4991 1866 5246" (an Aadhaar) as a phone number.
    Presidio's default score (0.4) is too low for validated numbers, so we raise it.
    """

    SCORE = 0.75

    def __init__(self):
        super().__init__(supported_regions=("IN",), supported_language=LANGUAGE)


# Uses the list of web endings that ships with tldextract, instead of downloading it
# from the internet on first use (servers may have no internet access, and it is slow)
_offline_domains = tldextract.TLDExtract(suffix_list_urls=())


class OfflineEmailRecognizer(EmailRecognizer):
    def __init__(self):
        super().__init__(supported_language=LANGUAGE)

    def validate_result(self, pattern_text: str):
        return _offline_domains(pattern_text).fqdn != ""


def our_recognizers() -> list[EntityRecognizer]:
    return [
        InPanRecognizer(),
        InIfscRecognizer(),
        InUpiRecognizer(),
        InBankAccountRecognizer(),
        InAadhaarAfterWordRecognizer(),
        IndiaFirstPhoneRecognizer(),
        OfflineEmailRecognizer(),
    ]
