"""Checking a template's field list (B26; forms.yaml "Create a form template",
TemplateValidationError, agreed with Aarti for F08).

check_fields(raw) returns the cleaned field list, or raises FieldListInvalid with the errors
in the contract's shape:

    details.fields         one entry per field sent, in the same order: {} when the field is
                           fine, else {attribute: [messages]}; rules nested:
                           {"rules": {"min": ["..."]}}
    details.fields_errors  errors about the list as a whole (["Field keys must be unique."])
"""

from __future__ import annotations

import re
from datetime import date

from rest_framework import serializers

FIELD_TYPES = (
    "text", "number", "date", "email", "phone", "aadhaar", "pan", "pincode", "choice", "boolean",
)  # fmt: skip
ALWAYS_SENSITIVE = {"aadhaar", "pan"}
TEXT_LIKE = {"text", "email", "phone", "pincode"}
# Which rules a type may have (anything else is an error on that rule)
RULES_FOR = {
    **{t: {"pattern", "min_length", "max_length"} for t in TEXT_LIKE},
    "number": {"min", "max"},
    "date": {"min_date", "max_date"},
}
ORDERED_PAIRS = (("min", "max"), ("min_length", "max_length"), ("min_date", "max_date"))
MIN_FIELDS, MAX_FIELDS = 1, 100
KEY_PATTERN = r"^[a-z][a-z0-9_]*$"

DUPLICATE_KEY = "Used by another field."
KEYS_NOT_UNIQUE = "Field keys must be unique."


class FieldListInvalid(Exception):
    def __init__(self, details: dict):
        super().__init__("Invalid field list.")
        self.details = details


class RulesSerializer(serializers.Serializer):
    pattern = serializers.CharField(max_length=500, required=False, trim_whitespace=False)
    min_length = serializers.IntegerField(min_value=0, required=False)
    max_length = serializers.IntegerField(min_value=1, required=False)
    min = serializers.FloatField(required=False)
    max = serializers.FloatField(required=False)
    min_date = serializers.DateField(required=False)
    max_date = serializers.DateField(required=False)


class FieldSerializer(serializers.Serializer):
    key = serializers.RegexField(KEY_PATTERN, max_length=100)
    label = serializers.CharField(max_length=200)
    type = serializers.ChoiceField(choices=FIELD_TYPES)
    required = serializers.BooleanField()
    sensitive = serializers.BooleanField()
    prompt = serializers.CharField(max_length=500, required=False, allow_null=True)
    help = serializers.CharField(max_length=1000, required=False, allow_null=True)
    choices = serializers.ListField(
        child=serializers.CharField(max_length=200, allow_blank=True),
        required=False,
        allow_null=True,
        max_length=100,
    )
    rules = RulesSerializer(required=False, allow_null=True)


def _check_one(raw) -> tuple[dict | None, dict]:
    """One field: (cleaned field or None, its errors)."""
    serializer = FieldSerializer(data=raw)
    if not serializer.is_valid():
        return None, dict(serializer.errors)
    data = dict(serializer.validated_data)
    errors: dict = {}
    rules = dict(data.get("rules") or {})

    rule_errors: dict = {}
    allowed = RULES_FOR.get(data["type"], set())
    for name in rules:
        if name not in allowed:
            rule_errors.setdefault(name, []).append(f"Not allowed for type {data['type']}.")
    for low, high in ORDERED_PAIRS:
        if low in rules and high in rules and rules[low] > rules[high]:
            rule_errors.setdefault(low, []).append(f"Must not be greater than {high}.")
    if "pattern" in rules:
        try:
            re.compile(rules["pattern"])
        except re.error:
            rule_errors.setdefault("pattern", []).append("Not a valid regular expression.")
    if rule_errors:
        errors["rules"] = rule_errors

    choices = data.get("choices")
    if data["type"] == "choice":
        cleaned = [choice.strip() for choice in choices or []]
        if not cleaned:
            errors["choices"] = ["Required for type choice."]
        elif any(not choice for choice in cleaned):
            errors["choices"] = ["Choices must not be empty."]
        elif len({c.casefold() for c in cleaned}) != len(cleaned):
            errors["choices"] = ["Choices must be unique."]
        choices = cleaned
    elif choices:
        errors["choices"] = ["Only allowed for type choice."]
    else:
        choices = None

    if errors:
        return None, errors
    return {
        "key": data["key"],
        "label": data["label"],
        "type": data["type"],
        "required": data["required"],
        # aadhaar / pan are always sensitive: set here, no error when false was sent
        "sensitive": data["sensitive"] or data["type"] in ALWAYS_SENSITIVE,
        "prompt": data.get("prompt"),
        "help": data.get("help"),
        "choices": choices,
        "rules": {name: _plain(value) for name, value in rules.items()},
    }, {}


def _plain(value):
    """For JSON: dates as YYYY-MM-DD, 18.0 as 18."""
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


def check_fields(raw) -> list[dict]:
    """The whole list: cleaned fields, or FieldListInvalid with every error at once."""
    if not isinstance(raw, list):
        raise FieldListInvalid({"fields_errors": ["Expected a list of fields."]})
    if not MIN_FIELDS <= len(raw) <= MAX_FIELDS:
        raise FieldListInvalid(
            {"fields_errors": [f"A template has {MIN_FIELDS} to {MAX_FIELDS} fields."]}
        )

    results = [_check_one(item) for item in raw]
    per_field = [errors for _, errors in results]
    list_errors: list[str] = []

    keys = [item.get("key") if isinstance(item, dict) else None for item in raw]
    duplicates = {key for key in keys if isinstance(key, str) and keys.count(key) > 1}
    if duplicates:
        list_errors.append(KEYS_NOT_UNIQUE)
        for index, key in enumerate(keys):
            if key in duplicates:
                per_field[index] = {**per_field[index]}
                per_field[index]["key"] = [*per_field[index].get("key", []), DUPLICATE_KEY]

    if any(per_field) or list_errors:
        details: dict = {"fields": per_field}
        if list_errors:
            details["fields_errors"] = list_errors
        raise FieldListInvalid(details)
    return [field for field, _ in results]
