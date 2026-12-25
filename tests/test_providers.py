"""AWS providers, checked against the real botocore API models with botocore's Stubber."""

import json

import boto3
import pytest
from botocore.stub import ANY, Stubber

from app.config import Settings
from app.providers.aws_sms import AwsSmsProvider
from app.providers.aws_whatsapp import AwsWhatsAppProvider, build_whatsapp_payload
from app.providers.base import OutboundMessage, ProviderError

MESSAGE_ID = "6f1c2d3e-0000-4000-8000-000000000001"


def make_settings(**overrides) -> Settings:
    values = {
        "api_key": "test-api-key-0123456789",
        "sms_provider": "aws",
        "whatsapp_provider": "aws",
        "whatsapp_phone_number_id": "phone-number-id-0123456789abcdef0123456789abcdef",
        "sms_origination_identity": "MYSHOP",
        "sms_configuration_set": "messaging",
        "sms_india_entity_id": "1101000000000000000",
        "sms_india_default_template_id": "1107000000000000000",
    }
    values.update(overrides)
    return Settings(**values)


def client(service: str):
    return boto3.client(
        service, region_name="ap-south-1", aws_access_key_id="test", aws_secret_access_key="test"
    )


def sms(to: str = "+919876543210", **content) -> OutboundMessage:
    return OutboundMessage(id=MESSAGE_ID, channel="sms", to=to, content={"text": "Your OTP is 123456", **content})


def test_sms_request_for_india_includes_dlt_parameters():
    sms_client = client("pinpoint-sms-voice-v2")
    provider = AwsSmsProvider(make_settings(), client=sms_client)
    expected = {
        "DestinationPhoneNumber": "+919876543210",
        "MessageBody": "Your OTP is 123456",
        "MessageType": "TRANSACTIONAL",
        "Context": {"message_id": MESSAGE_ID},
        "OriginationIdentity": "MYSHOP",
        "ConfigurationSetName": "messaging",
        "DestinationCountryParameters": {"IN_ENTITY_ID": "1101000000000000000", "IN_TEMPLATE_ID": "1107000000000000000"},
    }
    with Stubber(sms_client) as stub:
        stub.add_response("send_text_message", {"MessageId": "aws-sms-1"}, expected)
        result = provider.send(sms())
        stub.assert_no_pending_responses()
    assert result.provider_message_id == "aws-sms-1"
    assert result.request == expected


def test_sms_per_message_template_and_type_override_defaults():
    provider = AwsSmsProvider(make_settings(sms_dry_run=True), client=client("pinpoint-sms-voice-v2"))
    params = provider.build_request(sms(dlt_template_id="1107999", message_type="PROMOTIONAL"))
    assert params["DestinationCountryParameters"]["IN_TEMPLATE_ID"] == "1107999"
    assert params["MessageType"] == "PROMOTIONAL"
    assert params["DryRun"] is True


def test_sms_outside_india_has_no_dlt_parameters():
    provider = AwsSmsProvider(make_settings(), client=client("pinpoint-sms-voice-v2"))
    assert "DestinationCountryParameters" not in provider.build_request(sms(to="+447400123456"))


@pytest.mark.parametrize(
    ("code", "status", "retryable"),
    [
        ("ThrottlingException", 400, True),
        ("InternalServerException", 500, True),
        ("ValidationException", 400, False),
        ("ConflictException", 400, False),
        ("AccessDeniedException", 403, False),
    ],
)
def test_sms_errors_are_classified(code, status, retryable):
    sms_client = client("pinpoint-sms-voice-v2")
    provider = AwsSmsProvider(make_settings(), client=sms_client)
    with Stubber(sms_client) as stub:
        stub.add_client_error("send_text_message", service_error_code=code, service_message="boom", http_status_code=status)
        with pytest.raises(ProviderError) as info:
            provider.send(sms())
    assert info.value.retryable is retryable
    assert info.value.code == code
    assert info.value.request["DestinationPhoneNumber"] == "+919876543210"


def test_whatsapp_template_message():
    wa_client = client("socialmessaging")
    settings = make_settings()
    provider = AwsWhatsAppProvider(settings, client=wa_client)
    template = {
        "name": "order_update",
        "language": {"code": "en_US"},
        "components": [{"type": "body", "parameters": [{"type": "text", "text": "1234"}]}],
    }
    message = OutboundMessage(id=MESSAGE_ID, channel="whatsapp", to="+919876543210", content={"template": template})
    expected = {
        "originationPhoneNumberId": settings.whatsapp_phone_number_id,
        "message": ANY,
        "metaApiVersion": "v20.0",
    }
    with Stubber(wa_client) as stub:
        stub.add_response("send_whatsapp_message", {"messageId": "aws-wa-1"}, expected)
        result = provider.send(message)
        stub.assert_no_pending_responses()
    assert result.provider_message_id == "aws-wa-1"
    assert result.request == {
        "messaging_product": "whatsapp",
        "recipient_type": "individual",
        "to": "+919876543210",
        "type": "template",
        "template": template,
        "biz_opaque_callback_data": MESSAGE_ID,
    }


def test_whatsapp_text_payload_is_valid_json_bytes():
    payload = build_whatsapp_payload("+919876543210", {"text": "Hello"}, callback_data=MESSAGE_ID)
    assert payload["type"] == "text"
    assert payload["text"] == {"preview_url": False, "body": "Hello"}
    assert json.loads(json.dumps(payload).encode("utf-8")) == payload


def test_whatsapp_throttling_is_retryable():
    wa_client = client("socialmessaging")
    provider = AwsWhatsAppProvider(make_settings(), client=wa_client)
    message = OutboundMessage(id=MESSAGE_ID, channel="whatsapp", to="+919876543210", content={"text": "Hi"})
    with Stubber(wa_client) as stub:
        stub.add_client_error("send_whatsapp_message", service_error_code="ThrottledRequestException", http_status_code=429)
        with pytest.raises(ProviderError) as info:
            provider.send(message)
    assert info.value.retryable is True


def test_whatsapp_provider_requires_phone_number_id():
    with pytest.raises(ValueError, match="WHATSAPP_PHONE_NUMBER_ID"):
        make_settings(whatsapp_phone_number_id=None)
