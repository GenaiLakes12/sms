"""Phone number validation and formatting."""

import phonenumbers
from phonenumbers import NumberParseException, PhoneNumberFormat


class InvalidPhoneNumber(ValueError):
    pass


def normalize_phone(raw: str, default_region: str = "IN") -> str:
    """Return the number in E.164 format (e.g. +919876543210) or raise InvalidPhoneNumber.

    Numbers without a leading "+" are read as numbers of `default_region`.
    """
    candidate = (raw or "").strip()
    if not candidate:
        raise InvalidPhoneNumber("phone number is empty")
    try:
        parsed = phonenumbers.parse(candidate, default_region.upper())
    except NumberParseException as exc:
        raise InvalidPhoneNumber(f"cannot parse phone number {candidate!r}") from exc
    if not phonenumbers.is_valid_number(parsed):
        raise InvalidPhoneNumber(f"invalid phone number {candidate!r}")
    return phonenumbers.format_number(parsed, PhoneNumberFormat.E164)


def mask_phone(number: str) -> str:
    """Hide the middle digits for logs: +919876543210 -> +91******3210."""
    if len(number) <= 7:
        return "*" * len(number)
    return number[:3] + "*" * (len(number) - 7) + number[-4:]
