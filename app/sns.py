"""Amazon SNS HTTP(S) message verification.

https://docs.aws.amazon.com/sns/latest/dg/sns-verify-signature-of-message.html
A valid signature only proves the message came from SNS, so the topic must also be on
the SNS_ALLOWED_TOPIC_ARNS allow-list (anyone can create an SNS topic that posts to us).
"""

import base64
import binascii
import re
from functools import lru_cache
from urllib.parse import urlparse

import httpx
from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding

_SNS_HOST = re.compile(r"^sns\.[a-z0-9-]+\.amazonaws\.com(\.cn)?$")

_SIGNED_FIELDS = {
    "Notification": ("Message", "MessageId", "Subject", "Timestamp", "TopicArn", "Type"),
    "SubscriptionConfirmation": ("Message", "MessageId", "SubscribeURL", "Timestamp", "Token", "TopicArn", "Type"),
    "UnsubscribeConfirmation": ("Message", "MessageId", "SubscribeURL", "Timestamp", "Token", "TopicArn", "Type"),
}
_REQUIRED_FIELDS = {
    "Notification": ("Message", "MessageId", "Timestamp", "TopicArn", "Signature", "SigningCertURL"),
    "SubscriptionConfirmation": (
        "Message", "MessageId", "SubscribeURL", "Timestamp", "Token", "TopicArn", "Signature", "SigningCertURL",
    ),
}
_REQUIRED_FIELDS["UnsubscribeConfirmation"] = _REQUIRED_FIELDS["SubscriptionConfirmation"]


class SnsVerificationError(Exception):
    """The request is not a correctly signed SNS message from an allowed topic."""


class SnsCertificateUnavailable(Exception):
    """The SNS signing certificate could not be downloaded (temporary problem)."""


def is_sns_url(url: str) -> bool:
    try:
        parsed = urlparse(url)
        port = parsed.port
    except ValueError:  # e.g. a non-numeric port
        return False
    return (
        parsed.scheme == "https"
        and parsed.hostname is not None
        and _SNS_HOST.match(parsed.hostname) is not None
        and port in (None, 443)
    )


def string_to_sign(message: dict) -> str:
    fields = _SIGNED_FIELDS[message["Type"]]
    return "".join(f"{key}\n{message[key]}\n" for key in fields if message.get(key) is not None)


@lru_cache(maxsize=16)
def _fetch_certificate(url: str) -> x509.Certificate:
    try:
        response = httpx.get(url, timeout=5.0, follow_redirects=False)
        response.raise_for_status()
    except httpx.HTTPError as exc:
        raise SnsCertificateUnavailable(f"could not download {url}: {exc}") from exc
    return x509.load_pem_x509_certificate(response.content)


def verify_message(message: dict, allowed_topic_arns: frozenset[str]) -> None:
    message_type = message.get("Type")
    if message_type not in _SIGNED_FIELDS:
        raise SnsVerificationError(f"unsupported SNS message type {message_type!r}")
    missing = [
        key for key in _REQUIRED_FIELDS[message_type] if not isinstance(message.get(key), str) or not message[key]
    ]
    if missing:
        raise SnsVerificationError(f"missing fields: {', '.join(missing)}")
    if "Subject" in message and not isinstance(message["Subject"], (str, type(None))):
        raise SnsVerificationError("Subject must be a string")
    if message["TopicArn"] not in allowed_topic_arns:
        raise SnsVerificationError(f"topic {message['TopicArn']} is not in SNS_ALLOWED_TOPIC_ARNS")

    algorithm = {"1": hashes.SHA1(), "2": hashes.SHA256()}.get(str(message.get("SignatureVersion")))
    if algorithm is None:
        raise SnsVerificationError(f"unsupported SignatureVersion {message.get('SignatureVersion')!r}")
    cert_url = message["SigningCertURL"]
    if not is_sns_url(cert_url):
        raise SnsVerificationError(f"SigningCertURL is not an SNS URL: {cert_url}")
    try:
        signature = base64.b64decode(message["Signature"], validate=True)
    except (binascii.Error, ValueError) as exc:
        raise SnsVerificationError("Signature is not valid base64") from exc

    certificate = _fetch_certificate(cert_url)
    try:
        certificate.public_key().verify(
            signature, string_to_sign(message).encode("utf-8"), padding.PKCS1v15(), algorithm
        )
    except InvalidSignature as exc:
        raise SnsVerificationError("signature does not match") from exc


def confirm_subscription(message: dict) -> None:
    """Visit SubscribeURL so SNS starts delivering notifications to this endpoint."""
    url = message["SubscribeURL"]
    if not is_sns_url(url):
        raise SnsVerificationError(f"SubscribeURL is not an SNS URL: {url}")
    response = httpx.get(url, timeout=10.0, follow_redirects=False)
    response.raise_for_status()
