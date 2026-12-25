"""Create and query messages."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import Message
from app.schemas import SendMessageRequest


def build_content(request: SendMessageRequest, channel: str, settings: Settings) -> dict[str, Any]:
    if channel == "sms":
        content: dict[str, Any] = {"text": request.text}
        if request.sms_message_type:
            content["message_type"] = request.sms_message_type
        if request.sms_dlt_template_id:
            content["dlt_template_id"] = request.sms_dlt_template_id
        return content

    template = request.whatsapp_template
    if template is None:
        return {"text": request.text}
    body: dict[str, Any] = {
        "name": template.name,
        "language": {"code": template.language or settings.whatsapp_default_language},
    }
    if template.components is not None:
        body["components"] = template.components
    elif template.body_parameters:
        body["components"] = [
            {"type": "body", "parameters": [{"type": "text", "text": value} for value in template.body_parameters]}
        ]
    return {"template": body}


def _find_by_idempotency_key(session: Session, key: str) -> list[Message]:
    stmt = select(Message).where(Message.idempotency_key == key).order_by(Message.created_at, Message.to_number, Message.channel)
    return list(session.scalars(stmt))


def create_messages(
    session: Session, request: SendMessageRequest, idempotency_key: str | None, settings: Settings
) -> tuple[uuid.UUID, list[Message], bool]:
    """Queue one message per (number, channel). Returns (request_id, messages, created).

    With an Idempotency-Key that was already used, nothing new is queued and the
    messages from the first request are returned (created=False).
    """
    if idempotency_key:
        existing = _find_by_idempotency_key(session, idempotency_key)
        if existing:
            return existing[0].request_id, existing, False

    request_id = uuid.uuid4()
    messages = [
        Message(
            request_id=request_id,
            idempotency_key=idempotency_key,
            channel=channel,
            to_number=number,
            content=build_content(request, channel, settings),
        )
        for number in request.to
        for channel in request.channels
    ]
    session.add_all(messages)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        if idempotency_key:  # a concurrent request with the same key won the race
            existing = _find_by_idempotency_key(session, idempotency_key)
            if existing:
                return existing[0].request_id, existing, False
        raise
    return request_id, messages, True


def list_messages(
    session: Session,
    *,
    to: str | None = None,
    status: str | None = None,
    channel: str | None = None,
    request_id: uuid.UUID | None = None,
    limit: int = 50,
    offset: int = 0,
) -> list[Message]:
    stmt = select(Message)
    if to:
        stmt = stmt.where(Message.to_number == to)
    if status:
        stmt = stmt.where(Message.status == status)
    if channel:
        stmt = stmt.where(Message.channel == channel)
    if request_id:
        stmt = stmt.where(Message.request_id == request_id)
    stmt = stmt.order_by(Message.created_at.desc(), Message.id).limit(limit).offset(offset)
    return list(session.scalars(stmt))
