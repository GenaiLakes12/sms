import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response, status
from pymongo.errors import PyMongoError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_session
from app.models import Message
from app.mongo import get_event_log
from app.phone import InvalidPhoneNumber, normalize_phone
from app.schemas import (
    Channel,
    MessageEventOut,
    MessageList,
    MessageOut,
    SendMessageRequest,
    SendMessageResponse,
    Status,
)
from app.security import require_api_key
from app.services.messages import create_messages, list_messages

router = APIRouter(prefix="/api/v1/messages", tags=["messages"], dependencies=[Depends(require_api_key)])

SessionDep = Annotated[Session, Depends(get_session)]


@router.post(
    "",
    response_model=SendMessageResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Queue SMS and/or WhatsApp messages",
    responses={200: {"description": "Idempotency-Key already used; the original messages are returned"}},
)
def send_message(
    body: SendMessageRequest,
    response: Response,
    session: SessionDep,
    idempotency_key: Annotated[
        str | None,
        Header(max_length=128, description="Optional. Retrying with the same key never sends twice."),
    ] = None,
) -> SendMessageResponse:
    request_id, messages, created = create_messages(session, body, idempotency_key, get_settings())
    if not created:
        response.status_code = status.HTTP_200_OK
    return SendMessageResponse(request_id=request_id, messages=[MessageOut.model_validate(m) for m in messages])


@router.get("", response_model=MessageList, summary="List messages, newest first")
def get_messages(
    session: SessionDep,
    to: str | None = None,
    status_: Annotated[Status | None, Query(alias="status")] = None,
    channel: Channel | None = None,
    request_id: uuid.UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> MessageList:
    if to:
        try:
            to = normalize_phone(to, get_settings().default_country)
        except InvalidPhoneNumber as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    items = list_messages(
        session, to=to, status=status_, channel=channel, request_id=request_id, limit=limit, offset=offset
    )
    return MessageList(items=[MessageOut.model_validate(m) for m in items], limit=limit, offset=offset)


@router.get("/{message_id}", response_model=MessageOut, summary="Get one message and its delivery status")
def get_message(message_id: uuid.UUID, session: SessionDep) -> MessageOut:
    message = session.get(Message, message_id)
    if message is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="message not found")
    return MessageOut.model_validate(message)


@router.get(
    "/{message_id}/events",
    response_model=list[MessageEventOut],
    summary="Provider requests/responses and delivery events for a message (from MongoDB)",
)
def get_message_events(message_id: uuid.UUID, session: SessionDep) -> list[MessageEventOut]:
    if session.get(Message, message_id) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="message not found")
    try:
        docs = get_event_log().list_for_message(str(message_id))
    except PyMongoError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="event log (MongoDB) is unavailable") from exc
    return [
        MessageEventOut(
            id=str(doc["_id"]),
            kind=doc["kind"],
            channel=doc.get("channel"),
            data=doc.get("data") or {},
            created_at=doc["created_at"],
        )
        for doc in docs
    ]
