"""SMS through AWS End User Messaging SMS (boto3 client "pinpoint-sms-voice-v2")."""

from typing import Any

import boto3
from botocore.exceptions import BotoCoreError, ClientError

from app.config import Settings
from app.providers.base import BOTO_CONFIG, OutboundMessage, SendResult, provider_error_from_boto, response_summary


class AwsSmsProvider:
    name = "aws_sms"

    def __init__(self, settings: Settings, client: Any = None):
        self._settings = settings
        self._client = client or boto3.client(
            "pinpoint-sms-voice-v2", region_name=settings.aws_region, config=BOTO_CONFIG
        )

    def build_request(self, message: OutboundMessage) -> dict[str, Any]:
        settings = self._settings
        content = message.content
        params: dict[str, Any] = {
            "DestinationPhoneNumber": message.to,
            "MessageBody": content["text"],
            "MessageType": content.get("message_type") or settings.sms_default_message_type,
            # Echoed back in delivery events, so they can be matched to this message.
            "Context": {"message_id": message.id},
        }
        if settings.sms_origination_identity:
            params["OriginationIdentity"] = settings.sms_origination_identity
        if settings.sms_configuration_set:
            params["ConfigurationSetName"] = settings.sms_configuration_set

        # India local routes need the DLT entity ID and the ID of the template this text matches.
        template_id = content.get("dlt_template_id") or settings.sms_india_default_template_id
        if message.to.startswith("+91") and settings.sms_india_entity_id and template_id:
            params["DestinationCountryParameters"] = {
                "IN_ENTITY_ID": settings.sms_india_entity_id,
                "IN_TEMPLATE_ID": template_id,
            }
        if settings.sms_dry_run:
            params["DryRun"] = True
        return params

    def send(self, message: OutboundMessage) -> SendResult:
        params = self.build_request(message)
        try:
            response = self._client.send_text_message(**params)
        except (ClientError, BotoCoreError) as exc:
            raise provider_error_from_boto(exc, request=params) from exc
        return SendResult(
            provider_message_id=response["MessageId"],
            request=params,
            response=response_summary(response),
        )
