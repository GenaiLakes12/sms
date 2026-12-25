"""Turn SMS and WhatsApp delivery events (delivered through Amazon SNS) into status changes."""

from __future__ import annotations

import json
import logging
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Message
from app.mongo import EventLog

log = logging.getLogger(__name__)

# https://docs.aws.amazon.com/sms-voice/latest/userguide/configuration-sets-event-types.html
_SMS_EVENT_STATUS = {
    "TEXT_DELIVERED": "delivered",
    "TEXT_SUCCESSFUL": "sent",  # accepted by the carrier
    "TEXT_QUEUED": None,
    "TEXT_PENDING": None,
    "TEXT_BLOCKED": "failed",
    "TEXT_TTL_EXPIRED": "failed",
    "TEXT_CARRIER_UNREACHABLE": "failed",
    "TEXT_INVALID": "failed",
    "TEXT_INVALID_MESSAGE": "failed",
    "TEXT_CARRIER_BLOCKED": "failed",
    "TEXT_UNREACHABLE": "failed",
    "TEXT_SPAM": "failed",
    "TEXT_UNKNOWN": "failed",
    "TEXT_PROTECT_BLOCKED": "failed",
}

# https://docs.aws.amazon.com/social-messaging/latest/userguide/managing-event-destinations-status.html
_WHATSAPP_STATUS = {
    "sent": "sent",
    "delivered": "delivered",
    "read": "read",
    "failed": "failed",
    "whatsapp message handover failed": "failed",
}

_RANK = {"queued": 0, "sending": 1, "sent": 2, "delivered": 3, "read": 4}


@dataclass
class StatusUpdate:
    channel: str
    status: str | None  # None = record the event but leave the status unchanged
    message_id: str | None  # our ID, echoed back by the provider
    provider_message_id: str | None
    error: str | None = None
    occurred_at: datetime | None = None
    raw: dict[str, Any] = field(default_factory=dict)
    # Second ID to try, e.g. the AWS messageId in the event header (WhatsApp).
    alt_provider_message_id: str | None = None


@dataclass
class InboundMessage:
    channel: str
    from_number: str
    message_type: str | None
    text: str | None
    raw: dict[str, Any]


@dataclass
class ParsedEvent:
    recognized: bool
    updates: list[StatusUpdate] = field(default_factory=list)
    inbound: list[InboundMessage] = field(default_factory=list)


def parse_event(message: str) -> ParsedEvent:
    """Parse the `Message` field of an SNS notification."""
    try:
        body = json.loads(message)
    except ValueError:
        return ParsedEvent(recognized=False)
    if not isinstance(body, dict):
        return ParsedEvent(recognized=False)
    if str(body.get("eventType", "")).startswith("TEXT_"):
        return ParsedEvent(recognized=True, updates=[_parse_sms_event(body)])
    if "whatsAppWebhookEntry" in body:
        return _parse_whatsapp_event(body)
    return ParsedEvent(recognized=False)


def _parse_sms_event(body: dict[str, Any]) -> StatusUpdate:
    event_type = body["eventType"]
    status = _SMS_EVENT_STATUS.get(event_type)
    if status == "failed" and body.get("isFinal") is False:
        status = None  # intermediate failure; the final event decides
    error = None
    if status == "failed":
        error = f"{event_type}: {body.get('messageStatusDescription') or body.get('messageStatus') or 'not delivered'}"
    context = body.get("context") or {}
    return StatusUpdate(
        channel="sms",
        status=status,
        message_id=context.get("message_id"),
        provider_message_id=body.get("messageId"),
        error=error,
        occurred_at=_from_timestamp(body.get("eventTimestamp"), milliseconds=True),
        raw=body,
    )


def _parse_whatsapp_event(body: dict[str, Any]) -> ParsedEvent:
    entry = body.get("whatsAppWebhookEntry")
    if isinstance(entry, str):  # older events carry the WhatsApp payload as a JSON string
        try:
            entry = json.loads(entry)
        except ValueError:
            return ParsedEvent(recognized=False)
    if not isinstance(entry, dict):
        return ParsedEvent(recognized=False)

    parsed = parse_whatsapp_entry(entry)
    if len(parsed.updates) == 1 and isinstance(body.get("messageId"), str):
        # The AWS event header's messageId may be the ID SendWhatsAppMessage returned.
        parsed.updates[0].alt_provider_message_id = body["messageId"]
    return parsed


def parse_meta_webhook(body: dict[str, Any]) -> ParsedEvent:
    """Parse a webhook that Meta's WhatsApp Cloud API posts directly (WHATSAPP_PROVIDER=meta)."""
    if body.get("object") != "whatsapp_business_account":
        return ParsedEvent(recognized=False)
    parsed = ParsedEvent(recognized=True)
    for entry in body.get("entry") or []:
        if isinstance(entry, dict):
            part = parse_whatsapp_entry(entry)
            parsed.updates.extend(part.updates)
            parsed.inbound.extend(part.inbound)
    return parsed


def parse_whatsapp_entry(entry: dict[str, Any]) -> ParsedEvent:
    """Statuses and inbound messages from one WhatsApp webhook entry (same shape from AWS and Meta)."""
    parsed = ParsedEvent(recognized=True)
    for change in entry.get("changes") or []:
        value = (change.get("value") if isinstance(change, dict) else None) or {}
        for status in value.get("statuses") or []:
            if isinstance(status, dict):
                parsed.updates.append(_parse_whatsapp_status(status))
        for message in value.get("messages") or []:
            if not isinstance(message, dict):
                continue
            sender = str(message.get("from", ""))
            parsed.inbound.append(
                InboundMessage(
                    channel="whatsapp",
                    from_number=sender if sender.startswith("+") else f"+{sender}",
                    message_type=message.get("type"),
                    text=(message.get("text") or {}).get("body"),
                    raw=message,
                )
            )
    return parsed


def _parse_whatsapp_status(status: dict[str, Any]) -> StatusUpdate:
    raw_status = str(status.get("status", "")).strip().lower()
    mapped = _WHATSAPP_STATUS.get(raw_status)
    if raw_status.startswith("message retries exhausted"):
        mapped = "failed"
    error = None
    if mapped == "failed":
        details = []
        for err in status.get("errors") or []:
            text = f"{err.get('code', '')} {err.get('title') or err.get('message') or ''}".strip()
            extra = (err.get("error_data") or {}).get("details")
            details.append(f"{text}: {extra}" if extra else text)
        error = "; ".join(details) or status.get("status") or "failed"
    return StatusUpdate(
        channel="whatsapp",
        status=mapped,
        message_id=status.get("biz_opaque_callback_data"),
        provider_message_id=status.get("id"),
        error=error,
        occurred_at=_from_timestamp(status.get("timestamp")),
        raw=status,
    )


def _from_timestamp(value: Any, milliseconds: bool = False) -> datetime | None:
    try:
        seconds = float(value) / (1000 if milliseconds else 1)
        return datetime.fromtimestamp(seconds, UTC)
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def should_apply(current: str, new: str) -> bool:
    """Statuses only move forward; a late 'sent' event never overwrites 'delivered'."""
    if new == current:
        return False
    if new == "failed":
        return current not in ("delivered", "read")
    if current == "failed":
        return new in ("delivered", "read")  # proof of delivery beats an earlier failure report
    return _RANK.get(new, -1) > _RANK.get(current, -1)


def _find_message(session: Session, update: StatusUpdate) -> Message | None:
    if update.message_id:
        try:
            message_uuid = uuid.UUID(update.message_id)
        except ValueError:
            message_uuid = None
        if message_uuid:
            message = session.get(Message, message_uuid, with_for_update=True)
            if message is not None and message.channel == update.channel:
                return message
    for provider_id in (update.provider_message_id, update.alt_provider_message_id):
        if not provider_id:
            continue
        stmt = (
            select(Message)
            .where(Message.provider_message_id == provider_id, Message.channel == update.channel)
            .limit(1)
            .with_for_update()
        )
        message = session.scalars(stmt).first()
        if message is not None:
            return message
    return None


def apply_status_update(session: Session, update: StatusUpdate) -> Message | None:
    message = _find_message(session, update)
    if message is None:
        session.rollback()
        return None
    if update.status and should_apply(message.status, update.status):
        when = update.occurred_at or datetime.now(UTC)
        message.status = update.status
        if update.status == "failed":
            message.last_error = update.error
        else:
            message.sent_at = message.sent_at or when
        if update.status in ("delivered", "read"):
            message.delivered_at = message.delivered_at or when
        if update.status == "read":
            message.read_at = message.read_at or when
    session.commit()
    return message


def process_notification(session: Session, events: EventLog, sns_message: str) -> dict[str, int]:
    """Handle the `Message` of an SNS notification (AWS SMS and WhatsApp events)."""
    return apply_parsed_event(session, events, parse_event(sns_message), sns_message)


def apply_parsed_event(session: Session, events: EventLog, parsed: ParsedEvent, raw: str) -> dict[str, int]:
    if not parsed.recognized:
        events.record("unrecognized_event", data={"message": raw[:20000]})
        return {"updates": 0, "matched": 0, "inbound": 0}

    matched = 0
    for update in parsed.updates:
        message = apply_status_update(session, update)
        if message is not None:
            matched += 1
        else:
            log.info("no message found for %s event %s", update.channel, update.provider_message_id)
        events.record(
            "status_event",
            message_id=str(message.id) if message else None,
            channel=update.channel,
            data={
                "status": update.status,
                "error": update.error,
                "matched": message is not None,
                "event": update.raw,
            },
        )
    for inbound in parsed.inbound:
        events.record_inbound(
            channel=inbound.channel,
            from_number=inbound.from_number,
            message_type=inbound.message_type,
            text=inbound.text,
            raw=inbound.raw,
        )
    return {"updates": len(parsed.updates), "matched": matched, "inbound": len(parsed.inbound)}
