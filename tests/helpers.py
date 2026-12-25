"""Builds SNS messages signed with a throwaway key, like the ones SNS posts to the webhook."""

import base64
import json
import uuid
from datetime import UTC, datetime, timedelta

from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.x509.oid import NameOID

from app import sns

TOPIC_ARN = "arn:aws:sns:ap-south-1:123456789012:messaging-events"
CERT_URL = "https://sns.ap-south-1.amazonaws.com/SimpleNotificationService-test.pem"


def make_key_and_certificate() -> tuple[rsa.RSAPrivateKey, x509.Certificate]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "sns.amazonaws.com")])
    now = datetime.now(UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=1))
        .sign(key, hashes.SHA256())
    )
    return key, certificate


def sign(envelope: dict, key: rsa.RSAPrivateKey, version: str = "2") -> dict:
    signed = {**envelope, "SignatureVersion": version, "SigningCertURL": CERT_URL}
    algorithm = hashes.SHA256() if version == "2" else hashes.SHA1()
    signature = key.sign(sns.string_to_sign(signed).encode("utf-8"), padding.PKCS1v15(), algorithm)
    signed["Signature"] = base64.b64encode(signature).decode("ascii")
    return signed


def notification(message: dict | str, topic_arn: str = TOPIC_ARN) -> dict:
    return {
        "Type": "Notification",
        "MessageId": str(uuid.uuid4()),
        "TopicArn": topic_arn,
        "Message": message if isinstance(message, str) else json.dumps(message),
        "Timestamp": "2026-01-01T00:00:00.000Z",
        "UnsubscribeURL": "https://sns.ap-south-1.amazonaws.com/?Action=Unsubscribe",
    }


def subscription_confirmation(topic_arn: str = TOPIC_ARN) -> dict:
    return {
        "Type": "SubscriptionConfirmation",
        "MessageId": str(uuid.uuid4()),
        "Token": "token-123",
        "TopicArn": topic_arn,
        "Message": "You have chosen to subscribe to the topic.",
        "SubscribeURL": "https://sns.ap-south-1.amazonaws.com/?Action=ConfirmSubscription&Token=token-123",
        "Timestamp": "2026-01-01T00:00:00.000Z",
    }


def sms_event(event_type: str, *, message_id: str | None, provider_message_id: str = "sms-provider-id", is_final: bool = True) -> dict:
    status = event_type.removeprefix("TEXT_")
    event = {
        "eventType": event_type,
        "eventVersion": "1.0",
        "eventTimestamp": 1767225600000,
        "isFinal": is_final,
        "destinationPhoneNumber": "+919876543210",
        "messageId": provider_message_id,
        "messageType": "TRANSACTIONAL",
        "messageStatus": status,
        "messageStatusDescription": f"Message status {status.lower()}",
    }
    if message_id:
        event["context"] = {"message_id": message_id}
    return event


def whatsapp_status_event(
    status: str,
    *,
    callback_data: str | None,
    wamid: str = "wamid.TEST",
    as_string: bool = False,
    errors: list | None = None,
    header_message_id: str | None = None,
) -> dict:
    status_obj: dict = {"id": wamid, "status": status, "timestamp": "1767225600", "recipient_id": "919876543210"}
    if callback_data:
        status_obj["biz_opaque_callback_data"] = callback_data
    if errors:
        status_obj["errors"] = errors
    entry = {
        "id": "1234567890",
        "changes": [{"field": "messages", "value": {"messaging_product": "whatsapp", "statuses": [status_obj]}}],
    }
    return {
        "context": {"MetaWabaIds": [], "MetaPhoneNumberIds": []},
        "whatsAppWebhookEntry": json.dumps(entry) if as_string else entry,
        "aws_account_id": "123456789012",
        "message_timestamp": "2026-01-01T00:00:00Z",
        "messageId": header_message_id or str(uuid.uuid4()),
    }


META_APP_SECRET = "test-app-secret"


def meta_webhook(value: dict) -> dict:
    """A webhook body as Meta's WhatsApp Cloud API posts it."""
    return {
        "object": "whatsapp_business_account",
        "entry": [{"id": "1234567890", "changes": [{"field": "messages", "value": {"messaging_product": "whatsapp", **value}}]}],
    }


def meta_status_webhook(status: str, *, callback_data: str | None, wamid: str = "wamid.META", errors: list | None = None) -> dict:
    status_obj: dict = {"id": wamid, "status": status, "timestamp": "1767225600", "recipient_id": "919876543210"}
    if callback_data:
        status_obj["biz_opaque_callback_data"] = callback_data
    if errors:
        status_obj["errors"] = errors
    return meta_webhook({"statuses": [status_obj]})


def meta_signature(body: bytes, secret: str = META_APP_SECRET) -> str:
    import hashlib
    import hmac

    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def whatsapp_inbound_event(text: str, sender: str = "919876543210") -> dict:
    entry = {
        "id": "1234567890",
        "changes": [
            {
                "field": "messages",
                "value": {
                    "messaging_product": "whatsapp",
                    "messages": [
                        {"from": sender, "id": "wamid.IN", "timestamp": "1767225600", "type": "text", "text": {"body": text}}
                    ],
                },
            }
        ],
    }
    return {"context": {}, "whatsAppWebhookEntry": json.dumps(entry), "messageId": str(uuid.uuid4())}
