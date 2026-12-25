"""Worker retry, failure and recovery behaviour against a real PostgreSQL."""

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import update

from app.config import get_settings
from app.models import Message
from app.mongo import EventLog
from app.providers.base import OutboundMessage, ProviderError, SendResult
from app.services.status_events import StatusUpdate, apply_status_update
from app.worker import Worker, claim_batch, requeue_stale


class FakeProvider:
    def __init__(self, name="fake", error: Exception | None = None):
        self.name = name
        self.error = error
        self.sent: list[OutboundMessage] = []

    def send(self, message: OutboundMessage) -> SendResult:
        self.sent.append(message)
        if self.error:
            raise self.error
        return SendResult(provider_message_id=f"fake-{len(self.sent)}")


def queue_message(session_factory, channel="sms", **values) -> uuid.UUID:
    with session_factory() as session:
        message = Message(
            request_id=uuid.uuid4(), channel=channel, to_number="+919876543210", content={"text": "Hi"}, **values
        )
        session.add(message)
        session.commit()
        return message.id


def load(session_factory, message_id) -> Message:
    with session_factory() as session:
        return session.get(Message, message_id)


def make_worker(session_factory, mongo_db, provider) -> Worker:
    return Worker(get_settings(), session_factory, {"sms": provider, "whatsapp": provider}, EventLog(mongo_db))


def test_retryable_error_schedules_a_retry(session_factory, mongo_db):
    message_id = queue_message(session_factory)
    provider = FakeProvider(error=ProviderError("ThrottlingException: slow down", retryable=True))
    assert make_worker(session_factory, mongo_db, provider).run_once() == 1

    message = load(session_factory, message_id)
    assert message.status == "queued"
    assert message.attempts == 1
    assert message.last_error == "ThrottlingException: slow down"
    assert message.next_attempt_at > datetime.now(UTC) + timedelta(seconds=5)
    # Not due yet, so the next run does nothing.
    assert make_worker(session_factory, mongo_db, provider).run_once() == 0
    assert mongo_db["message_events"].count_documents({"kind": "send_retry_scheduled"}) == 1


def test_permanent_error_fails_immediately(session_factory, mongo_db):
    message_id = queue_message(session_factory)
    provider = FakeProvider(error=ProviderError("ValidationException: bad number", retryable=False))
    make_worker(session_factory, mongo_db, provider).run_once()
    message = load(session_factory, message_id)
    assert (message.status, message.attempts) == ("failed", 1)


def test_retries_stop_after_max_attempts(session_factory, mongo_db):
    max_attempts = get_settings().worker_max_attempts
    message_id = queue_message(session_factory, attempts=max_attempts - 1)
    provider = FakeProvider(error=ProviderError("ThrottlingException", retryable=True))
    make_worker(session_factory, mongo_db, provider).run_once()
    message = load(session_factory, message_id)
    assert (message.status, message.attempts) == ("failed", max_attempts)


def test_unexpected_exception_fails_without_retry(session_factory, mongo_db):
    message_id = queue_message(session_factory)
    make_worker(session_factory, mongo_db, FakeProvider(error=KeyError("text"))).run_once()
    message = load(session_factory, message_id)
    assert message.status == "failed"
    assert message.last_error.startswith("internal error")


def test_claimed_messages_are_not_claimed_twice(session_factory):
    for _ in range(3):
        queue_message(session_factory)
    with session_factory() as first, session_factory() as second:
        claimed = claim_batch(first, 2)
        claimed_again = claim_batch(second, 10)
    assert len(claimed) == 2
    assert len(claimed_again) == 1
    assert not {job.id for job in claimed} & {job.id for job in claimed_again}


def test_stale_sending_messages_are_recovered(session_factory):
    settings = get_settings()
    old = datetime.now(UTC) - timedelta(seconds=settings.worker_stale_after + 60)
    retry_id = queue_message(session_factory, status="sending", locked_at=old, attempts=1)
    give_up_id = queue_message(session_factory, status="sending", locked_at=old, attempts=settings.worker_max_attempts)
    fresh_id = queue_message(session_factory, status="sending", locked_at=datetime.now(UTC), attempts=1)

    with session_factory() as session:
        assert requeue_stale(session, settings) == 2

    assert load(session_factory, retry_id).status == "queued"
    assert load(session_factory, give_up_id).status == "failed"
    assert load(session_factory, fresh_id).status == "sending"


def test_early_delivery_event_is_not_overwritten_by_worker(session_factory, mongo_db):
    message_id = queue_message(session_factory)

    class DeliveredDuringSend(FakeProvider):
        def send(self, message: OutboundMessage) -> SendResult:
            result = super().send(message)
            # The delivery receipt arrives before the worker records the send.
            with session_factory() as session:
                update_event = StatusUpdate(channel="sms", status="delivered", message_id=message.id, provider_message_id=None)
                apply_status_update(session, update_event)
            return result

    make_worker(session_factory, mongo_db, DeliveredDuringSend()).run_once()
    message = load(session_factory, message_id)
    assert message.status == "delivered"
    assert message.provider_message_id == "fake-1"


def test_message_taken_over_by_another_worker_is_not_sent_twice(session_factory, mongo_db):
    queue_message(session_factory)
    with session_factory() as session:
        [old_claim] = claim_batch(session, 10)
    # Another worker recovered the message as stale and claimed it again.
    with session_factory() as session:
        session.execute(update(Message).values(status="queued", next_attempt_at=datetime.now(UTC) - timedelta(seconds=1)))
        session.commit()
    with session_factory() as session:
        [new_claim] = claim_batch(session, 10)
    assert new_claim.attempts == old_claim.attempts + 1

    provider = FakeProvider()
    make_worker(session_factory, mongo_db, provider).process(old_claim)
    assert provider.sent == []


def test_stopping_releases_unsent_claimed_messages(session_factory, mongo_db):
    ids = [queue_message(session_factory) for _ in range(2)]
    worker = make_worker(session_factory, mongo_db, FakeProvider())
    worker.stop()
    assert worker.run_once() == 2  # claimed, then handed back without sending
    for message_id in ids:
        message = load(session_factory, message_id)
        assert (message.status, message.attempts) == ("queued", 0)
