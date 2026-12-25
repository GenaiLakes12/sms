"""API request and response models."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, field_validator, model_validator

from app.config import get_settings
from app.phone import InvalidPhoneNumber, normalize_phone

Channel = Literal["sms", "whatsapp"]
Status = Literal["queued", "sending", "sent", "delivered", "read", "failed"]

SMS_MAX_CHARS = 1600
WHATSAPP_TEXT_MAX_CHARS = 4096
MAX_RECIPIENTS = 1000


class WhatsAppTemplate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=512, description="Name of an approved template in your WhatsApp Business Account.")
    language: str | None = Field(
        default=None, max_length=16, description="Template language code, e.g. en_US. Defaults to WHATSAPP_DEFAULT_LANGUAGE."
    )
    body_parameters: list[str] = Field(
        default_factory=list, max_length=50, description="Values for {{1}}, {{2}}, ... in the template body, in order."
    )
    components: list[dict[str, Any]] | None = Field(
        default=None,
        description="Raw Meta template components (headers, buttons). When set, body_parameters is ignored.",
    )


class SendMessageRequest(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "examples": [
                {"to": ["9876543210"], "channels": ["sms", "whatsapp"], "text": "Your order 1234 has shipped."},
                {
                    "to": ["+919876543210"],
                    "channels": ["whatsapp"],
                    "whatsapp_template": {"name": "order_update", "language": "en_US", "body_parameters": ["1234"]},
                },
            ]
        },
    )

    to: list[str] = Field(
        min_length=1,
        max_length=MAX_RECIPIENTS,
        description="Phone number(s). Numbers without +<country code> are read as DEFAULT_COUNTRY numbers.",
    )
    channels: list[Channel] = Field(min_length=1, max_length=2)
    text: str | None = Field(
        default=None,
        min_length=1,
        max_length=WHATSAPP_TEXT_MAX_CHARS,
        description="SMS body. Also sent as WhatsApp free-form text when no whatsapp_template is given.",
    )
    whatsapp_template: WhatsAppTemplate | None = None
    sms_message_type: Literal["TRANSACTIONAL", "PROMOTIONAL"] | None = None
    sms_dlt_template_id: str | None = Field(
        default=None, max_length=64, description="India DLT template ID matching this text. Defaults to SMS_INDIA_DEFAULT_TEMPLATE_ID."
    )

    @field_validator("to", mode="before")
    @classmethod
    def _accept_single_number(cls, value: Any) -> Any:
        """Accept "9876543210", 9876543210 or a list of either."""

        def as_text(item: Any) -> Any:
            return str(item) if isinstance(item, int) and not isinstance(item, bool) else item

        if isinstance(value, list):
            return [as_text(item) for item in value]
        if isinstance(value, (str, int)) and not isinstance(value, bool):
            return [as_text(value)]
        return value

    @field_validator("to")
    @classmethod
    def _normalize_numbers(cls, numbers: list[str]) -> list[str]:
        region = get_settings().default_country
        normalized: list[str] = []
        errors: list[str] = []
        for raw in numbers:
            try:
                normalized.append(normalize_phone(raw, region))
            except InvalidPhoneNumber as exc:
                errors.append(str(exc))
        if errors:
            raise ValueError("; ".join(errors[:10]))
        return list(dict.fromkeys(normalized))  # drop duplicates, keep order

    @field_validator("channels")
    @classmethod
    def _unique_channels(cls, channels: list[Channel]) -> list[Channel]:
        return list(dict.fromkeys(channels))

    @model_validator(mode="after")
    def _check_content(self) -> SendMessageRequest:
        if "sms" in self.channels:
            if not self.text:
                raise ValueError("'text' is required when sending SMS")
            if len(self.text) > SMS_MAX_CHARS:
                raise ValueError(f"SMS text can be at most {SMS_MAX_CHARS} characters")
        if "whatsapp" in self.channels and not (self.text or self.whatsapp_template):
            raise ValueError("'text' or 'whatsapp_template' is required when sending WhatsApp")
        return self


class MessageOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    request_id: uuid.UUID
    channel: Channel
    # Read from Message.to_number, but also accept "to" so responses can be re-validated.
    to: str = Field(validation_alias=AliasChoices("to", "to_number"))
    status: Status
    content: dict[str, Any]
    provider: str | None
    provider_message_id: str | None
    attempts: int
    last_error: str | None
    created_at: datetime
    updated_at: datetime
    sent_at: datetime | None
    delivered_at: datetime | None
    read_at: datetime | None


class SendMessageResponse(BaseModel):
    request_id: uuid.UUID
    messages: list[MessageOut]


class MessageList(BaseModel):
    items: list[MessageOut]
    limit: int
    offset: int


class MessageEventOut(BaseModel):
    id: str
    kind: str
    channel: str | None
    data: dict[str, Any]
    created_at: datetime
