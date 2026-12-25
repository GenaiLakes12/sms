import json

import pytest

from app.services.status_events import parse_event, parse_meta_webhook, should_apply
from tests.helpers import meta_status_webhook, meta_webhook, sms_event, whatsapp_inbound_event, whatsapp_status_event

MESSAGE_ID = "6f1c2d3e-0000-4000-8000-000000000001"


def test_sms_delivered_event_is_matched_by_context():
    parsed = parse_event(json.dumps(sms_event("TEXT_DELIVERED", message_id=MESSAGE_ID)))
    assert parsed.recognized
    [update] = parsed.updates
    assert (update.channel, update.status, update.message_id) == ("sms", "delivered", MESSAGE_ID)
    assert update.provider_message_id == "sms-provider-id"
    assert update.occurred_at is not None


def test_final_sms_failure_carries_reason():
    [update] = parse_event(json.dumps(sms_event("TEXT_CARRIER_BLOCKED", message_id=MESSAGE_ID))).updates
    assert update.status == "failed"
    assert update.error.startswith("TEXT_CARRIER_BLOCKED")


def test_intermediate_sms_failure_does_not_change_status():
    event = sms_event("TEXT_CARRIER_UNREACHABLE", message_id=MESSAGE_ID, is_final=False)
    [update] = parse_event(json.dumps(event)).updates
    assert update.status is None


@pytest.mark.parametrize("as_string", [True, False])
def test_whatsapp_status_is_matched_by_callback_data(as_string):
    event = whatsapp_status_event("read", callback_data=MESSAGE_ID, as_string=as_string)
    [update] = parse_event(json.dumps(event)).updates
    assert (update.channel, update.status, update.message_id) == ("whatsapp", "read", MESSAGE_ID)
    assert update.provider_message_id == "wamid.TEST"


def test_whatsapp_event_header_id_is_kept_as_fallback():
    event = whatsapp_status_event("delivered", callback_data=None, header_message_id="aws-wa-1")
    [update] = parse_event(json.dumps(event)).updates
    assert update.message_id is None
    assert (update.provider_message_id, update.alt_provider_message_id) == ("wamid.TEST", "aws-wa-1")


def test_whatsapp_failure_errors_are_summarized():
    errors = [{"code": 131047, "title": "Re-engagement message", "error_data": {"details": "more than 24 hours"}}]
    event = whatsapp_status_event("failed", callback_data=MESSAGE_ID, errors=errors)
    [update] = parse_event(json.dumps(event)).updates
    assert update.status == "failed"
    assert update.error == "131047 Re-engagement message: more than 24 hours"


@pytest.mark.parametrize(
    ("raw_status", "expected"),
    [
        ("WhatsApp Message Handover Failed", "failed"),
        ("Message retries exhausted, dropping message.", "failed"),
        ("WhatsApp Message Handover Succeeded", None),
        ("accepted", None),
        ("delivered", "delivered"),
    ],
)
def test_whatsapp_aws_generated_statuses(raw_status, expected):
    [update] = parse_event(json.dumps(whatsapp_status_event(raw_status, callback_data=MESSAGE_ID))).updates
    assert update.status == expected


def test_whatsapp_inbound_message():
    parsed = parse_event(json.dumps(whatsapp_inbound_event("STOP")))
    assert parsed.updates == []
    [inbound] = parsed.inbound
    assert (inbound.from_number, inbound.text, inbound.message_type) == ("+919876543210", "STOP", "text")


@pytest.mark.parametrize("message", ["not json", "[]", json.dumps({"something": "else"})])
def test_unknown_events_are_not_recognized(message):
    assert not parse_event(message).recognized


def test_meta_webhook_status_and_reply():
    errors = [{"code": 131047, "title": "Re-engagement message"}]
    [update] = parse_meta_webhook(meta_status_webhook("failed", callback_data=MESSAGE_ID, errors=errors)).updates
    assert (update.channel, update.status, update.message_id) == ("whatsapp", "failed", MESSAGE_ID)
    assert update.provider_message_id == "wamid.META"
    assert update.error == "131047 Re-engagement message"

    reply = meta_webhook({"messages": [{"from": "919876543210", "type": "text", "text": {"body": "hi"}}]})
    [inbound] = parse_meta_webhook(reply).inbound
    assert (inbound.from_number, inbound.text) == ("+919876543210", "hi")


def test_meta_webhook_for_other_objects_is_not_recognized():
    assert not parse_meta_webhook({"object": "page", "entry": []}).recognized


@pytest.mark.parametrize(
    ("current", "new", "expected"),
    [
        ("sending", "sent", True),
        ("sent", "delivered", True),
        ("delivered", "read", True),
        ("delivered", "sent", False),
        ("read", "delivered", False),
        ("sent", "failed", True),
        ("delivered", "failed", False),
        ("failed", "delivered", True),
        ("failed", "sent", False),
        ("sent", "sent", False),
    ],
)
def test_status_only_moves_forward(current, new, expected):
    assert should_apply(current, new) is expected
