import pytest

from app import sns
from tests.helpers import TOPIC_ARN, notification, sign, subscription_confirmation

ALLOWED = frozenset({TOPIC_ARN})


@pytest.mark.parametrize("version", ["1", "2"])
def test_valid_signatures_are_accepted(signing_key, version):
    sns.verify_message(sign(notification({"hello": "world"}), signing_key, version), ALLOWED)
    sns.verify_message(sign(subscription_confirmation(), signing_key, version), ALLOWED)


def test_subject_is_part_of_the_signature(signing_key):
    message = sign({**notification("x"), "Subject": "status"}, signing_key)
    sns.verify_message(message, ALLOWED)
    with pytest.raises(sns.SnsVerificationError):
        sns.verify_message({**message, "Subject": "changed"}, ALLOWED)


def test_tampered_message_is_rejected(signing_key):
    message = sign(notification({"eventType": "TEXT_DELIVERED"}), signing_key)
    message["Message"] = message["Message"].replace("DELIVERED", "BLOCKED")
    with pytest.raises(sns.SnsVerificationError, match="signature"):
        sns.verify_message(message, ALLOWED)


def test_topic_must_be_allowed(signing_key):
    other_topic = "arn:aws:sns:ap-south-1:999999999999:someone-else"
    message = sign(notification("x", topic_arn=other_topic), signing_key)
    with pytest.raises(sns.SnsVerificationError, match="not in SNS_ALLOWED_TOPIC_ARNS"):
        sns.verify_message(message, ALLOWED)
    with pytest.raises(sns.SnsVerificationError):
        sns.verify_message(sign(notification("x"), signing_key), frozenset())


def test_certificate_must_come_from_sns(signing_key):
    message = sign(notification("x"), signing_key)
    message["SigningCertURL"] = "https://evil.example.com/cert.pem"
    with pytest.raises(sns.SnsVerificationError, match="SigningCertURL"):
        sns.verify_message(message, ALLOWED)


def test_unknown_signature_version_and_missing_fields(signing_key):
    message = sign(notification("x"), signing_key)
    with pytest.raises(sns.SnsVerificationError, match="SignatureVersion"):
        sns.verify_message({**message, "SignatureVersion": "3"}, ALLOWED)
    with pytest.raises(sns.SnsVerificationError, match="missing"):
        sns.verify_message({k: v for k, v in message.items() if k != "Signature"}, ALLOWED)
    with pytest.raises(sns.SnsVerificationError, match="type"):
        sns.verify_message({**message, "Type": "Other"}, ALLOWED)
    with pytest.raises(sns.SnsVerificationError, match="missing"):
        sns.verify_message({**message, "TopicArn": ["not", "a", "string"]}, ALLOWED)


@pytest.mark.parametrize(
    ("url", "ok"),
    [
        ("https://sns.ap-south-1.amazonaws.com/SimpleNotificationService-abc.pem", True),
        ("https://sns.cn-north-1.amazonaws.com.cn/cert.pem", True),
        ("http://sns.ap-south-1.amazonaws.com/cert.pem", False),
        ("https://sns.ap-south-1.amazonaws.com.evil.com/cert.pem", False),
        ("https://evil.com/sns.ap-south-1.amazonaws.com/cert.pem", False),
        ("https://sns.ap-south-1.amazonaws.com:8443/cert.pem", False),
        ("https://sns.ap-south-1.amazonaws.com:abc/cert.pem", False),
    ],
)
def test_is_sns_url(url, ok):
    assert sns.is_sns_url(url) is ok
