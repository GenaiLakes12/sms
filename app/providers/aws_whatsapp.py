"""WhatsApp through AWS End User Messaging Social (boto3 client "socialmessaging")."""

import json
from typing import Any

import boto3
from botocore.exceptions import BotoCoreError, ClientError

from app.config import Settings
from app.providers.base import BOTO_CONFIG, OutboundMessage, SendResult, provider_error_from_boto, response_summary


def build_whatsapp_payload(to: str, content: dict[str, Any], callback_data: str | None = None) -> dict[str, Any]:
    """Build a WhatsApp Cloud API message object (the body AWS passes through to Meta)."""
    payload: dict[str, Any] = {"messaging_product": "whatsapp", "recipient_type": "individual", "to": to}
    if "template" in content:
        payload["type"] = "template"
        payload["template"] = content["template"]
    else:
        payload["type"] = "text"
        payload["text"] = {"preview_url": False, "body": content["text"]}
    if callback_data:
        # WhatsApp returns this value in status events, so they can be matched to this message.
        payload["biz_opaque_callback_data"] = callback_data
    return payload


class AwsWhatsAppProvider:
    name = "aws_whatsapp"

    def __init__(self, settings: Settings, client: Any = None):
        self._settings = settings
        self._client = client or boto3.client("socialmessaging", region_name=settings.aws_region, config=BOTO_CONFIG)

    def send(self, message: OutboundMessage) -> SendResult:
        payload = build_whatsapp_payload(message.to, message.content, callback_data=message.id)
        try:
            response = self._client.send_whatsapp_message(
                originationPhoneNumberId=self._settings.whatsapp_phone_number_id,
                message=json.dumps(payload).encode("utf-8"),
                metaApiVersion=self._settings.whatsapp_meta_api_version,
            )
        except (ClientError, BotoCoreError) as exc:
            raise provider_error_from_boto(exc, request=payload) from exc
        return SendResult(
            provider_message_id=response["messageId"],
            request=payload,
            response=response_summary(response),
        )
