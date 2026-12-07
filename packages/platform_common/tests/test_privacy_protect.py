"""Privacy layers 2 + 3: personal data is found AND masked before saving (B17).

"Done when": tests with sample messages show each type of personal data is detected and
masked before saving. `saved` below stands for what a service writes to its database.
"""

import pytest

from platform_common.privacy import protect
from tests.test_privacy_detect import MUST_FIND, MUST_NOT_FIND


@pytest.mark.parametrize(("data_type", "text", "value"), MUST_FIND)
def test_each_type_is_masked_before_saving(data_type, text, value):
    result = protect(text)
    saved = result.text

    assert value not in saved
    assert f"<{data_type}_1>" in saved
    assert result.contains_personal_data
    assert data_type in result.personal_data_types


@pytest.mark.parametrize("text", MUST_NOT_FIND)
def test_normal_messages_are_saved_unchanged(text):
    result = protect(text)

    assert result.text == text
    assert not result.contains_personal_data
    assert result.personal_data_types == []
    assert result.tokens == {}


def test_a_full_support_message():
    text = (
        "Hi, I am Ravi Kumar. My order didn't arrive. Call me on +91 98765 43210 "
        "or mail ravi.kumar@example.com. Refund to a/c 50100123456789, IFSC HDFC0001234."
    )

    result = protect(text)

    assert result.text == (
        "Hi, I am <PERSON_1>. My order didn't arrive. Call me on <PHONE_NUMBER_1> "
        "or mail <EMAIL_ADDRESS_1>. Refund to a/c <IN_BANK_ACCOUNT_1>, IFSC <IN_IFSC_1>."
    )
    assert result.personal_data_types == [
        "EMAIL_ADDRESS",
        "IN_BANK_ACCOUNT",
        "IN_IFSC",
        "PERSON",
        "PHONE_NUMBER",
    ]


def test_the_real_values_are_kept_apart_for_the_vault():
    result = protect("Call 9876543210, Aadhaar 4991 1866 5246")

    assert result.tokens == {
        "<PHONE_NUMBER_1>": "9876543210",
        "<IN_AADHAAR_1>": "4991 1866 5246",
    }


def test_the_same_value_gets_the_same_token():
    result = protect("Call 98765 43210. Again: 98765-43210. Or my wife: 91234 56789")

    assert (
        result.text
        == "Call <PHONE_NUMBER_1>. Again: <PHONE_NUMBER_1>. Or my wife: <PHONE_NUMBER_2>"
    )
    assert len(result.tokens) == 2


def test_mask_keeps_only_the_last_four():
    result = protect("Aadhaar 4991 1866 5246, card 4111-1111-1111-1111", default_action="mask")

    assert result.text == "Aadhaar XXXX XXXX 5246, card XXXX-XXXX-XXXX-1111"
    assert result.tokens == {}


def test_short_values_are_masked_completely():
    result = protect("I am Ravi Kumar", default_action="mask")

    assert result.text == "I am XXXX XXXXX"


def test_remove():
    result = protect("My card is 4111 1111 1111 1111", default_action="remove")

    assert result.text == "My card is [removed]"


def test_actions_per_type():
    result = protect(
        "Ravi Kumar, Aadhaar 4991 1866 5246, card 4111 1111 1111 1111",
        actions={"IN_AADHAAR": "mask", "CREDIT_CARD": "remove"},
    )

    assert result.text == "<PERSON_1>, Aadhaar XXXX XXXX 5246, card [removed]"


def test_unknown_actions_are_refused():
    with pytest.raises(ValueError):
        protect("9876543210", default_action="encrypt")


def test_printing_the_result_never_shows_personal_data():
    result = protect("Call me on 9876543210")

    assert "9876543210" not in repr(result)
    assert "9876543210" not in str(result)
