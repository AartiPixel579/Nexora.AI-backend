"""Privacy layer 2: find personal data with Presidio + our Indian checks (B17).

Real Presidio and the real spaCy model (nothing faked): what the tests see is what the
services will see. Each type has messages that MUST be found and messages that must NOT
be found (a random number is not an Aadhaar, "May" is not a person).
"""

import pytest

from platform_common.privacy import PERSONAL_DATA_TYPES, find_personal_data


def found(text: str) -> list[tuple[str, str]]:
    """[(type, the text that was found)] - only tests look at the text itself."""
    return [(f.type, text[f.start : f.end]) for f in find_personal_data(text)]


# One or more messages per type; the value in the middle must be found with that type
MUST_FIND = [
    ("PERSON", "Hi, I am Ravi Kumar and I need help", "Ravi Kumar"),
    ("PERSON", "Please ask Priya Sharma to call back", "Priya Sharma"),
    ("EMAIL_ADDRESS", "Mail me at ravi.kumar@example.com please", "ravi.kumar@example.com"),
    ("EMAIL_ADDRESS", "Write to sales@acme.co.in", "sales@acme.co.in"),
    ("PHONE_NUMBER", "Call me on +91 98765 43210", "+91 98765 43210"),
    ("PHONE_NUMBER", "My number is 9876543210", "9876543210"),
    ("PHONE_NUMBER", "Or try 098765 43210 after 6", "098765 43210"),
    ("PHONE_NUMBER", "Office: 022-2345 6789", "022-2345 6789"),
    ("PHONE_NUMBER", "UK office +44 20 7946 0958", "+44 20 7946 0958"),
    ("CREDIT_CARD", "My card is 4111 1111 1111 1111", "4111 1111 1111 1111"),
    ("IBAN_CODE", "IBAN DE89370400440532013000 for the refund", "DE89370400440532013000"),
    ("IP_ADDRESS", "My IP is 192.168.1.20", "192.168.1.20"),
    ("IN_AADHAAR", "My Aadhaar is 4991 1866 5246", "4991 1866 5246"),
    ("IN_AADHAAR", "aadhaar number 499118665246", "499118665246"),
    ("IN_AADHAAR", "Ref 4991 1866 5246 from the form", "4991 1866 5246"),  # checksum only
    ("IN_PAN", "PAN: ABCPK1234F", "ABCPK1234F"),
    ("IN_PAN", "my pan card is AAACB1234C", "AAACB1234C"),
    ("IN_BANK_ACCOUNT", "My account number is 123456789012", "123456789012"),
    ("IN_BANK_ACCOUNT", "a/c no: 50100123456789", "50100123456789"),
    ("IN_BANK_ACCOUNT", "Acct # 1234-5678-9012", "1234-5678-9012"),
    ("IN_IFSC", "IFSC SBIN0001234", "SBIN0001234"),
    ("IN_IFSC", "branch code HDFC0001234", "HDFC0001234"),
    ("IN_UPI_ID", "Pay to ravi@okhdfc", "ravi@okhdfc"),
    ("IN_UPI_ID", "UPI 9876543210@ybl", "9876543210@ybl"),
]


@pytest.mark.parametrize(("data_type", "text", "value"), MUST_FIND)
def test_each_type_of_personal_data_is_found(data_type, text, value):
    assert (data_type, value) in found(text)


def test_every_type_has_a_sample():
    assert {sample[0] for sample in MUST_FIND} == set(PERSONAL_DATA_TYPES)


# Normal customer messages: nothing in them is personal data
MUST_NOT_FIND = [
    "Do you deliver to Pune on Monday?",
    "May I pay in May?",
    "Will the price go down in June?",
    "Is the price 4999 rupees for model X200?",
    "Order 123456789012 was shipped yesterday",  # 12 digits, but no Aadhaar checksum
    "Ref 4991 1866 5247 from the form",  # 12 digits, wrong checksum, no "Aadhaar"
    "Ticket ABCDE1234F is open",  # PAN-like, but D is not a valid PAN holder type
    "Card 4111 1111 1111 1112",  # fails the card checksum
    "Account 12345 is closed",  # too short for an account number
    "I have an account with you, order 123456789012",  # "account" not followed by it
    "Visit https://example.com/help for the PAN card page",
    "Version 10.2.3 is out",
    "",
    "   ",
]


@pytest.mark.parametrize("text", MUST_NOT_FIND)
def test_normal_messages_are_left_alone(text):
    assert found(text) == []


@pytest.mark.parametrize(
    "text",
    ["My Aadhaar is 4991 1866 5246", "PAN ABCPK1234F please", "My UPI is ravi@okhdfc"],
)
def test_id_words_are_not_mistaken_for_names(text):
    # spaCy on its own calls "My Aadhaar" or "PAN ABCPK1234F" a person
    assert "PERSON" not in [data_type for data_type, _ in found(text)]


def test_a_mistyped_aadhaar_after_the_word_aadhaar_is_still_protected():
    # wrong checksum, but "Aadhaar" says what it is: almost the real number
    assert found("My Aadhaar is 4991 1866 5247") == [("IN_AADHAAR", "4991 1866 5247")]


def test_other_countries_numbers_need_the_country_code():
    # with +: found; written the German national way it could be anything
    assert found("Berlin office +49 30 901820") == [("PHONE_NUMBER", "+49 30 901820")]


def test_a_number_after_account_is_a_bank_account_not_a_card():
    # 50100123456789 also passes the card checksum; the word "a/c" decides
    assert found("a/c no: 50100123456789") == [("IN_BANK_ACCOUNT", "50100123456789")]


def test_an_email_is_not_also_a_upi_id():
    assert found("ravi@example.com") == [("EMAIL_ADDRESS", "ravi@example.com")]


def test_a_mixed_message_finds_everything_once_in_order():
    text = (
        "Hi I am Ravi Kumar, call +91 98765 43210, Aadhaar 4991 1866 5246, "
        "PAN ABCPK1234F, a/c 50100123456789 IFSC HDFC0001234, UPI ravi@okhdfc"
    )

    assert [data_type for data_type, _ in found(text)] == [
        "PERSON",
        "PHONE_NUMBER",
        "IN_AADHAAR",
        "IN_PAN",
        "IN_BANK_ACCOUNT",
        "IN_IFSC",
        "IN_UPI_ID",
    ]


def test_findings_hold_no_personal_data():
    finding = find_personal_data("Call me on 9876543210")[0]

    assert "9876543210" not in repr(finding)
    assert (finding.type, finding.start, finding.end) == ("PHONE_NUMBER", 11, 21)
    assert 0 < finding.score <= 1


def test_only_the_asked_types_are_searched():
    text = "Ravi Kumar, 9876543210"

    assert [f.type for f in find_personal_data(text, types=["PHONE_NUMBER"])] == ["PHONE_NUMBER"]


def test_unknown_types_are_refused():
    with pytest.raises(ValueError):
        find_personal_data("hello", types=["US_SSN"])


def test_a_higher_minimum_score_finds_less():
    text = "Pay to ravi@okhdfc"  # UPI scores 0.7 without the word "upi"

    assert find_personal_data(text, min_score=0.6)
    assert find_personal_data(text, min_score=0.8) == []
