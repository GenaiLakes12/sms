import pytest

from app.phone import InvalidPhoneNumber, mask_phone, normalize_phone


@pytest.mark.parametrize(
    "raw",
    ["9876543210", "+91 98765 43210", "+91-98765-43210", "09876543210", "919876543210", " 9876543210 "],
)
def test_indian_numbers_are_normalized_to_e164(raw):
    assert normalize_phone(raw, "IN") == "+919876543210"


def test_number_with_country_code_ignores_default_region():
    assert normalize_phone("+44 7400 123456", "IN") == "+447400123456"


@pytest.mark.parametrize("raw", ["", "   ", "abc", "12345", "+91 12345"])
def test_invalid_numbers_are_rejected(raw):
    with pytest.raises(InvalidPhoneNumber):
        normalize_phone(raw, "IN")


def test_mask_phone_hides_middle_digits():
    assert mask_phone("+919876543210") == "+91******3210"
