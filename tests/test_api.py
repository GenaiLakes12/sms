"""End-to-end flow against real PostgreSQL and MongoDB: API -> worker -> SNS webhook."""

import json

import pytest

from app import sns
from app.config import get_settings
from app.mongo import EventLog
from app.providers import build_providers
from app.worker import Worker
from tests.helpers import (
    meta_signature,
    meta_status_webhook,
    meta_webhook,
    notification,
    sign,
    sms_event,
    subscription_confirmation,
    whatsapp_inbound_event,
    whatsapp_status_event,
)


def run_worker_once(session_factory, mongo_db) -> int:
    settings = get_settings()
    return Worker(settings, session_factory, build_providers(settings), EventLog(mongo_db)).run_once()


def post_sns(client, envelope):
    # SNS posts JSON with a text/plain content type.
    return client.post("/webhooks/sns", content=json.dumps(envelope), headers={"Content-Type": "text/plain; charset=UTF-8"})


def test_health_endpoints(client):
    assert client.get("/health").json() == {"status": "ok"}
    ready = client.get("/health/ready")
    assert ready.status_code == 200
    assert ready.json()["checks"] == {"postgres": "ok", "mongo": "ok"}


def test_api_key_is_required(client):
    body = {"to": "9876543210", "channels": ["sms"], "text": "hi"}
    assert client.post("/api/v1/messages", json=body, headers={"X-API-Key": "wrong-key-wrong-key"}).status_code == 401
    del client.headers["X-API-Key"]
    assert client.post("/api/v1/messages", json=body).status_code == 401
    assert client.get("/api/v1/messages").status_code == 401


def test_send_queues_one_message_per_number_and_channel(client):
    response = client.post(
        "/api/v1/messages",
        json={"to": ["9876543210", "+91 98765 43210", "+447400123456"], "channels": ["sms", "whatsapp"], "text": "Hello"},
    )
    assert response.status_code == 202
    body = response.json()
    messages = body["messages"]
    assert len(messages) == 4  # duplicate number removed
    assert {(m["to"], m["channel"]) for m in messages} == {
        ("+919876543210", "sms"),
        ("+919876543210", "whatsapp"),
        ("+447400123456", "sms"),
        ("+447400123456", "whatsapp"),
    }
    assert all(m["status"] == "queued" and m["request_id"] == body["request_id"] for m in messages)
    listed = client.get("/api/v1/messages", params={"request_id": body["request_id"]}).json()
    assert len(listed["items"]) == 4


@pytest.mark.parametrize(
    "body",
    [
        {"to": "12345", "channels": ["sms"], "text": "hi"},
        {"to": "9876543210", "channels": ["sms"]},
        {"to": "9876543210", "channels": ["whatsapp"]},
        {"to": "9876543210", "channels": ["email"], "text": "hi"},
        {"to": [], "channels": ["sms"], "text": "hi"},
        {"to": "9876543210", "channels": ["sms"], "text": "x" * 1601},
        {"to": "9876543210", "channels": ["sms"], "text": "hi", "unknown": 1},
    ],
)
def test_invalid_requests_are_rejected(client, body):
    assert client.post("/api/v1/messages", json=body).status_code == 422


def test_whatsapp_template_is_stored_in_meta_format(client):
    response = client.post(
        "/api/v1/messages",
        json={
            "to": "9876543210",
            "channels": ["whatsapp"],
            "whatsapp_template": {"name": "order_update", "body_parameters": ["Ravi", "1234"]},
        },
    )
    assert response.status_code == 202
    [message] = response.json()["messages"]
    assert message["content"] == {
        "template": {
            "name": "order_update",
            "language": {"code": "en_US"},
            "components": [
                {"type": "body", "parameters": [{"type": "text", "text": "Ravi"}, {"type": "text", "text": "1234"}]}
            ],
        }
    }


def test_idempotency_key_prevents_duplicates(client):
    body = {"to": "9876543210", "channels": ["sms", "whatsapp"], "text": "Your OTP is 1234"}
    first = client.post("/api/v1/messages", json=body, headers={"Idempotency-Key": "order-1234"})
    second = client.post("/api/v1/messages", json=body, headers={"Idempotency-Key": "order-1234"})
    assert (first.status_code, second.status_code) == (202, 200)
    assert {m["id"] for m in first.json()["messages"]} == {m["id"] for m in second.json()["messages"]}
    assert len(client.get("/api/v1/messages").json()["items"]) == 2


def test_get_unknown_message_returns_404(client):
    missing = "00000000-0000-4000-8000-000000000000"
    assert client.get(f"/api/v1/messages/{missing}").status_code == 404
    assert client.get(f"/api/v1/messages/{missing}/events").status_code == 404


def test_full_flow_send_then_delivery_events(client, session_factory, mongo_db, signing_key):
    response = client.post("/api/v1/messages", json={"to": "9876543210", "channels": ["sms", "whatsapp"], "text": "Hi"})
    messages = {m["channel"]: m for m in response.json()["messages"]}

    assert run_worker_once(session_factory, mongo_db) == 2
    for channel, message in messages.items():
        sent = client.get(f"/api/v1/messages/{message['id']}").json()
        assert sent["status"] == "sent", channel
        assert sent["provider"] == f"console_{channel}"
        assert sent["provider_message_id"].startswith("console-")
        assert sent["attempts"] == 1
        assert sent["sent_at"] is not None

    # SMS delivery receipt (matched through the Context we sent)
    sms_id = messages["sms"]["id"]
    delivered = post_sns(client, sign(notification(sms_event("TEXT_DELIVERED", message_id=sms_id)), signing_key))
    assert delivered.status_code == 200
    assert delivered.json()["matched"] == 1
    sms_message = client.get(f"/api/v1/messages/{sms_id}").json()
    assert sms_message["status"] == "delivered"
    assert sms_message["delivered_at"] is not None

    # WhatsApp read receipt (matched through biz_opaque_callback_data), then a late "delivered"
    wa_id = messages["whatsapp"]["id"]
    for status in ("read", "delivered"):
        event = whatsapp_status_event(status, callback_data=wa_id)
        assert post_sns(client, sign(notification(event), signing_key)).status_code == 200
    wa_message = client.get(f"/api/v1/messages/{wa_id}").json()
    assert wa_message["status"] == "read"
    assert wa_message["read_at"] is not None and wa_message["delivered_at"] is not None

    kinds = [event["kind"] for event in client.get(f"/api/v1/messages/{wa_id}/events").json()]
    assert kinds == ["sent", "status_event", "status_event"]

    listed = client.get("/api/v1/messages", params={"to": "+919876543210", "status": "read"}).json()
    assert [m["id"] for m in listed["items"]] == [wa_id]


def test_sms_delivery_event_matches_by_provider_id_without_context(client, session_factory, mongo_db, signing_key):
    response = client.post("/api/v1/messages", json={"to": "9876543210", "channels": ["sms"], "text": "Hi"})
    message_id = response.json()["messages"][0]["id"]
    run_worker_once(session_factory, mongo_db)
    provider_id = client.get(f"/api/v1/messages/{message_id}").json()["provider_message_id"]

    event = sms_event("TEXT_BLOCKED", message_id=None, provider_message_id=provider_id)
    assert post_sns(client, sign(notification(event), signing_key)).json()["matched"] == 1
    failed = client.get(f"/api/v1/messages/{message_id}").json()
    assert failed["status"] == "failed"
    assert failed["last_error"].startswith("TEXT_BLOCKED")


def test_whatsapp_event_without_callback_data_matches_by_aws_message_id(client, session_factory, mongo_db, signing_key):
    response = client.post("/api/v1/messages", json={"to": "9876543210", "channels": ["whatsapp"], "text": "Hi"})
    message_id = response.json()["messages"][0]["id"]
    run_worker_once(session_factory, mongo_db)
    provider_id = client.get(f"/api/v1/messages/{message_id}").json()["provider_message_id"]

    errors = [{"code": 131026, "title": "Message undeliverable"}]
    event = whatsapp_status_event("failed", callback_data=None, header_message_id=provider_id, errors=errors)
    assert post_sns(client, sign(notification(event), signing_key)).json()["matched"] == 1
    failed = client.get(f"/api/v1/messages/{message_id}").json()
    assert (failed["status"], failed["last_error"]) == ("failed", "131026 Message undeliverable")


def test_inbound_whatsapp_is_stored_in_mongo(client, mongo_db, signing_key):
    response = post_sns(client, sign(notification(whatsapp_inbound_event("Hello")), signing_key))
    assert response.json()["inbound"] == 1
    stored = mongo_db["inbound_messages"].find_one({"from": "+919876543210"})
    assert stored["text"] == "Hello"


def test_unmatched_and_unrecognized_events_are_accepted(client, mongo_db, signing_key):
    unmatched = whatsapp_status_event("delivered", callback_data="00000000-0000-4000-8000-000000000000")
    assert post_sns(client, sign(notification(unmatched), signing_key)).json()["matched"] == 0
    assert post_sns(client, sign(notification({"foo": "bar"}), signing_key)).status_code == 200
    assert mongo_db["message_events"].count_documents({"kind": "unrecognized_event"}) == 1


def test_sns_requests_are_verified(client, signing_key):
    good = sign(notification(sms_event("TEXT_DELIVERED", message_id=None)), signing_key)
    assert post_sns(client, {**good, "Message": "{}"}).status_code == 403
    other = sign(notification("{}", topic_arn="arn:aws:sns:ap-south-1:999999999999:other"), signing_key)
    assert post_sns(client, other).status_code == 403
    assert client.post("/webhooks/sns", content="not json").status_code == 400


def test_subscription_confirmation_visits_subscribe_url(client, signing_key, monkeypatch):
    visited = []
    monkeypatch.setattr(sns.httpx, "get", lambda url, **kwargs: visited.append(url) or FakeResponse())
    message = sign(subscription_confirmation(), signing_key)
    response = post_sns(client, message)
    assert response.json() == {"status": "confirmed"}
    assert visited == [message["SubscribeURL"]]


class FakeResponse:
    def raise_for_status(self):
        return None


def post_meta(client, payload, signature=None):
    body = json.dumps(payload).encode()
    headers = {
        "Content-Type": "application/json",
        "X-Hub-Signature-256": meta_signature(body) if signature is None else signature,
    }
    return client.post("/webhooks/meta", content=body, headers=headers)


def test_meta_webhook_verification(client):
    params = {"hub.mode": "subscribe", "hub.verify_token": "test-verify-token", "hub.challenge": "1158201444"}
    ok = client.get("/webhooks/meta", params=params)
    assert (ok.status_code, ok.text) == (200, "1158201444")
    assert client.get("/webhooks/meta", params={**params, "hub.verify_token": "wrong"}).status_code == 403


def test_meta_webhook_updates_status_and_stores_replies(client, session_factory, mongo_db):
    response = client.post("/api/v1/messages", json={"to": "9876543210", "channels": ["whatsapp"], "text": "Hi"})
    message_id = response.json()["messages"][0]["id"]
    run_worker_once(session_factory, mongo_db)

    for status in ("delivered", "read"):
        result = post_meta(client, meta_status_webhook(status, callback_data=message_id))
        assert result.status_code == 200
        assert result.json()["matched"] == 1
    assert client.get(f"/api/v1/messages/{message_id}").json()["status"] == "read"

    reply = meta_webhook({"messages": [{"from": "919876543210", "type": "text", "text": {"body": "thanks"}}]})
    assert post_meta(client, reply).json()["inbound"] == 1
    assert mongo_db["inbound_messages"].find_one({"from": "+919876543210"})["text"] == "thanks"


def test_meta_webhook_failure_shows_the_reason(client, session_factory, mongo_db):
    response = client.post("/api/v1/messages", json={"to": "9876543210", "channels": ["whatsapp"], "text": "Hi"})
    message_id = response.json()["messages"][0]["id"]
    run_worker_once(session_factory, mongo_db)

    errors = [{"code": 131047, "title": "Re-engagement message", "error_data": {"details": "more than 24 hours"}}]
    post_meta(client, meta_status_webhook("failed", callback_data=message_id, errors=errors))
    failed = client.get(f"/api/v1/messages/{message_id}").json()
    assert failed["status"] == "failed"
    assert failed["last_error"] == "131047 Re-engagement message: more than 24 hours"


def test_meta_webhook_rejects_bad_signatures(client):
    payload = meta_status_webhook("read", callback_data=None)
    assert post_meta(client, payload, signature="sha256=" + "0" * 64).status_code == 403
    assert post_meta(client, payload, signature="").status_code == 403
    assert post_meta(client, payload, signature=meta_signature(b"other body")).status_code == 403
