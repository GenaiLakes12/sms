"""Delivery receipts and inbound messages.

- /webhooks/sns: Amazon SNS (AWS SMS and AWS WhatsApp), checked by SNS signature + topic allow-list.
- /webhooks/meta: Meta's WhatsApp Cloud API, checked by the X-Hub-Signature-256 HMAC (app secret).
Neither uses the API key: the callers (AWS, Meta) can't send it.
"""

import hashlib
import hmac
import json
import logging
from typing import Annotated

import httpx
from fastapi import APIRouter, HTTPException, Query, Request, status
from fastapi.responses import PlainTextResponse
from starlette.concurrency import run_in_threadpool

from app import sns
from app.config import get_settings
from app.db import get_sessionmaker
from app.mongo import get_event_log
from app.services.status_events import apply_parsed_event, parse_meta_webhook, process_notification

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


@router.get("/webhooks/meta", summary="Meta webhook verification (WHATSAPP_PROVIDER=meta)", response_class=PlainTextResponse)
def meta_webhook_verify(
    mode: Annotated[str, Query(alias="hub.mode")] = "",
    verify_token: Annotated[str, Query(alias="hub.verify_token")] = "",
    challenge: Annotated[str, Query(alias="hub.challenge", max_length=200)] = "",
) -> PlainTextResponse:
    expected = get_settings().meta_webhook_verify_token
    if (
        mode == "subscribe"
        and expected is not None
        and hmac.compare_digest(verify_token.encode("utf-8"), expected.get_secret_value().encode("utf-8"))
    ):
        return PlainTextResponse(challenge)
    raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="verification failed")


@router.post("/webhooks/meta", summary="Meta WhatsApp delivery receipts and replies (WHATSAPP_PROVIDER=meta)")
async def meta_webhook(request: Request) -> dict:
    body = await request.body()
    if len(body) > MAX_BODY_BYTES:
        raise HTTPException(status_code=413, detail="body too large")
    signature = request.headers.get("x-hub-signature-256", "")
    return await run_in_threadpool(handle_meta_body, body, signature)


def handle_meta_body(body: bytes, signature: str) -> dict:
    secret = get_settings().meta_app_secret
    if secret is None:
        log.warning("rejected Meta webhook: META_APP_SECRET is not set")
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="webhook not configured")
    expected = "sha256=" + hmac.new(secret.get_secret_value().encode("utf-8"), body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(signature.encode("utf-8"), expected.encode("utf-8")):
        log.warning("rejected Meta webhook: bad X-Hub-Signature-256")
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="invalid signature")
    try:
        payload = json.loads(body)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="body is not JSON") from exc
    if not isinstance(payload, dict):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="unexpected body")

    with get_sessionmaker()() as session:
        result = apply_parsed_event(
            session, get_event_log(), parse_meta_webhook(payload), body.decode("utf-8", errors="replace")
        )
    return {"status": "ok", **result}
