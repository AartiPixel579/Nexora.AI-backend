"""Privacy layer 1: keep only the fields that are needed (B17)."""

from platform_common.privacy import keep_only


def test_only_the_allowed_fields_are_kept():
    form = {"name": "Ravi", "email": "ravi@example.com", "aadhaar": "4991 1866 5246"}

    result = keep_only(form, ["name", "email"])

    assert result.data == {"name": "Ravi", "email": "ravi@example.com"}
    assert result.dropped == ["aadhaar"]


def test_only_field_names_are_reported_never_values():
    result = keep_only({"aadhaar": "4991 1866 5246", "pan": "ABCPK1234F"}, [])

    assert result.data == {}
    assert result.dropped == ["aadhaar", "pan"]
    assert "4991" not in repr(result.dropped)


def test_allowed_fields_that_are_missing_are_simply_absent():
    assert keep_only({"name": "Ravi"}, ["name", "phone"]).data == {"name": "Ravi"}


def test_the_original_data_is_not_changed():
    form = {"name": "Ravi", "secret": "x"}

    keep_only(form, ["name"])

    assert form == {"name": "Ravi", "secret": "x"}


def test_layer_1_works_without_presidio_installed():
    # keep_only must not import Presidio (services without the [privacy] extra use it)
    import platform_common.privacy as privacy

    assert privacy.keep_only is keep_only
