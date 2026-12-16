"""Checking a template's field list: the rules and error shape agreed for F08
(forms.yaml, TemplateValidationError)."""

import pytest

from tests.conftest import field, template_body

pytestmark = pytest.mark.django_db
URL = "/v1/forms/templates"


def details(admin, fields, method="post", url=URL):
    response = getattr(admin, method)(url, template_body(fields=fields), format="json")
    assert response.status_code == 400, response.content
    body = response.json()["error"]
    assert body["code"] == "validation_error"
    return body["details"]


def test_errors_are_per_field_in_order_with_rules_nested(admin):
    found = details(admin, [
        field("a"),
        field("age", type="number", rules={"min": 99, "max": 18}),
        field("colour", type="choice"),
    ])  # fmt: skip

    assert found == {
        "fields": [
            {},
            {"rules": {"min": ["Must not be greater than max."]}},
            {"choices": ["Required for type choice."]},
        ]
    }


def test_duplicate_keys_are_marked_on_every_duplicate(admin):
    found = details(admin, [field("name"), field("email", type="email"), field("name")])

    assert found == {
        "fields": [
            {"key": ["Used by another field."]},
            {},
            {"key": ["Used by another field."]},
        ],
        "fields_errors": ["Field keys must be unique."],
    }


@pytest.mark.parametrize(
    "bad, expected",
    [
        ({"key": "Full Name"}, "key"),
        ({"key": "1st"}, "key"),
        ({"type": "signature"}, "type"),
        ({"label": ""}, "label"),
        ({"required": "maybe"}, "required"),
    ],
)
def test_basic_attributes(admin, bad, expected):
    item = field()
    item.update(bad)

    assert list(details(admin, [item])["fields"][0]) == [expected]


def test_required_attributes_are_required(admin):
    found = details(admin, [{"key": "x"}])["fields"][0]

    assert set(found) == {"label", "type", "required", "sensitive"}


@pytest.mark.parametrize(
    "type_, rules, wrong",
    [
        ("number", {"pattern": "^[0-9]+$"}, "pattern"),
        ("text", {"min": 1}, "min"),
        ("date", {"max_length": 5}, "max_length"),
        ("email", {"min_date": "2026-01-01"}, "min_date"),
        ("boolean", {"min_length": 1}, "min_length"),
        ("choice", {"pattern": "x"}, "pattern"),
        ("aadhaar", {"max": 5}, "max"),
    ],
)
def test_rules_only_for_their_types(admin, type_, rules, wrong):
    extra = {"choices": ["A"]} if type_ == "choice" else {}
    found = details(admin, [field("x", type=type_, rules=rules, **extra)])

    assert found["fields"][0] == {"rules": {wrong: [f"Not allowed for type {type_}."]}}


@pytest.mark.parametrize(
    "type_, rules, low",
    [
        ("number", {"min": 5, "max": 4}, "min"),
        ("text", {"min_length": 10, "max_length": 3}, "min_length"),
        ("date", {"min_date": "2027-01-02", "max_date": "2027-01-01"}, "min_date"),
    ],
)
def test_lower_bounds_must_not_be_above_upper_bounds(admin, type_, rules, low):
    found = details(admin, [field("x", type=type_, rules=rules)])

    assert found["fields"][0]["rules"][low][0].startswith("Must not be greater than")


def test_pattern_must_be_a_valid_regex(admin):
    found = details(admin, [field("x", rules={"pattern": "([a-z"})])

    assert found["fields"][0] == {"rules": {"pattern": ["Not a valid regular expression."]}}


@pytest.mark.parametrize(
    "choices, message",
    [
        (None, "Required for type choice."),
        ([], "Required for type choice."),
        (["Yes", "  "], "Choices must not be empty."),
        (["Yes", "yes"], "Choices must be unique."),
    ],
)
def test_choices_for_choice_fields(admin, choices, message):
    found = details(admin, [field("x", type="choice", choices=choices)])

    assert found["fields"][0] == {"choices": [message]}


def test_choices_only_for_choice_fields(admin):
    found = details(admin, [field("x", choices=["A", "B"])])

    assert found["fields"][0] == {"choices": ["Only allowed for type choice."]}


@pytest.mark.parametrize("fields", [[], "not a list", [field(f"f{n}") for n in range(101)]])
def test_the_list_itself(admin, fields):
    assert set(details(admin, fields)) == {"fields_errors"}


def test_name_errors_and_field_errors_come_together(admin):
    response = admin.post(URL, {"name": "", "fields": [field("Bad Key")]}, format="json")

    found = response.json()["error"]["details"]
    assert set(found) == {"name", "fields"}


def test_the_same_checks_when_changing(admin):
    template = admin.post(URL, template_body(), format="json").json()

    found = details(admin, [field("a"), field("a")], "patch", f"{URL}/{template['id']}")

    assert found["fields_errors"] == ["Field keys must be unique."]
    assert admin.get(f"{URL}/{template['id']}").json()["version"] == 1


def test_valid_rules_are_kept_as_sent(admin):
    response = admin.post(URL, template_body(fields=[
        field("age", type="number", rules={"min": 18, "max": 99.5}),
        field("born", type="date", rules={"min_date": "1900-01-01", "max_date": "2026-12-31"}),
        field("pin", type="pincode", rules={"pattern": "^[1-9][0-9]{5}$", "min_length": 6}),
        field("plan", type="choice", choices=[" Basic ", "Premium"], prompt="Which plan?"),
    ]), format="json")  # fmt: skip

    assert response.status_code == 201, response.content
    saved = {f["key"]: f for f in response.json()["fields"]}
    assert saved["age"]["rules"] == {"min": 18, "max": 99.5}
    assert saved["born"]["rules"] == {"min_date": "1900-01-01", "max_date": "2026-12-31"}
    assert saved["pin"]["rules"] == {"pattern": "^[1-9][0-9]{5}$", "min_length": 6}
    assert (saved["plan"]["choices"], saved["plan"]["prompt"]) == (
        ["Basic", "Premium"],
        "Which plan?",
    )
