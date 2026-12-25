"""Amazon SNS endpoint for SMS delivery receipts and WhatsApp status/inbound events.

Requests are authenticated by the SNS signature plus the topic allow-list, not the API key.
"""

import json
import logging

import httpx
from fastapi import APIRouter, HTTPException, Request, status
from starlette.concurrency import run_in_threadpool

from app import sns
from app.config import get_settings
from app.db import get_sessionmaker
from app.mongo import get_event_log
from app.services.status_events import process_notification

log = logging.getLogger(__name__)

router = APIRouter(tags=["webhooks"])

MAX_BODY_BYTES = 512 * 1024  # SNS messages are at most 256 KB


@router.post("/webhooks/sns", summary="Amazon SNS subscription endpoint (HTTPS)")
async def sns_webhook(request: Request) -> dict:
    body = await request.body()
    if len(body) > MAX_BODY_BYTES:
        raise HTTPException(status_code=413, detail="body too large")
    # Signature checks, HTTP calls and database work are blocking; keep them off the event loop.
    return await run_in_threadpool(handle_sns_body, body)


def handle_sns_body(body: bytes) -> dict:
    settings = get_settings()
    try:
        envelope = json.loads(body)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="body is not JSON") from exc
    if not isinstance(envelope, dict):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="body is not an SNS message")

    try:
        sns.verify_message(envelope, settings.allowed_topic_arns)
    except sns.SnsVerificationError as exc:
        log.warning("rejected SNS request: %s", exc)
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="invalid SNS message") from exc
    except sns.SnsCertificateUnavailable as exc:
        log.warning("%s", exc)
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="try again later") from exc

    events = get_event_log()
    message_type = envelope["Type"]
    topic_arn = envelope["TopicArn"]

    if message_type == "SubscriptionConfirmation":
        events.record("sns_subscription_confirmation", data={"topic_arn": topic_arn})
        if not settings.sns_auto_confirm:
            log.info("SNS subscription for %s not confirmed (SNS_AUTO_CONFIRM=false)", topic_arn)
            return {"status": "ignored"}
        try:
            sns.confirm_subscription(envelope)
        except (httpx.HTTPError, sns.SnsVerificationError) as exc:
            log.error("could not confirm SNS subscription for %s: %s", topic_arn, exc)
            raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail="confirmation failed") from exc
        log.info("confirmed SNS subscription for %s", topic_arn)
        return {"status": "confirmed"}

    if message_type == "UnsubscribeConfirmation":
        events.record("sns_unsubscribe_confirmation", data={"topic_arn": topic_arn})
        return {"status": "ok"}

    with get_sessionmaker()() as session:
        result = process_notification(session, events, envelope["Message"])
    return {"status": "ok", **result}
