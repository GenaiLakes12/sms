"""Background worker: `python -m app.worker`.

Claims queued messages from PostgreSQL with FOR UPDATE SKIP LOCKED, sends them through the
configured provider, and records the outcome. Several workers can run at the same time
(`docker compose up -d --scale worker=3`).
"""

from __future__ import annotations

import logging
import random
import signal
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

from pymongo.errors import PyMongoError
from sqlalchemy import case, func, null, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings, get_settings, setup_logging
from app.db import get_sessionmaker
from app.models import Message
from app.mongo import EventLog, get_event_log
from app.phone import mask_phone
from app.providers import OutboundMessage, Provider, ProviderError, build_providers

log = logging.getLogger("app.worker")

HEARTBEAT_FILE = Path("/tmp/worker-heartbeat")
STALE_CHECK_INTERVAL = 60.0
BACKOFF_BASE_SECONDS = 15
BACKOFF_MAX_SECONDS = 900

messages = Message.__table__


@dataclass(frozen=True)
class Job:
    id: uuid.UUID
    channel: str
    to_number: str
    content: dict[str, Any]
    attempts: int


def backoff_seconds(attempt: int) -> float:
    delay = min(BACKOFF_BASE_SECONDS * 2 ** (attempt - 1), BACKOFF_MAX_SECONDS)
    return delay * random.uniform(0.8, 1.2)


def claim_batch(session: Session, batch_size: int) -> list[Job]:
    # The alias keeps the subquery independent of the outer UPDATE (no correlation).
    candidates = messages.alias("candidates")
    due = (
        select(candidates.c.id)
        .where(candidates.c.status == "queued", candidates.c.next_attempt_at <= func.now())
        .order_by(candidates.c.next_attempt_at)
        .limit(batch_size)
        .with_for_update(skip_locked=True)
    )
    stmt = (
        update(messages)
        .where(messages.c.id.in_(due))
        .values(status="sending", locked_at=func.now(), attempts=messages.c.attempts + 1)
        .returning(
            messages.c.id, messages.c.channel, messages.c.to_number, messages.c.content, messages.c.attempts
        )
    )
    rows = session.execute(stmt).all()
    session.commit()
    return [Job(*row) for row in rows]


def requeue_stale(session: Session, settings: Settings) -> int:
    """Recover messages left in 'sending' by a worker that crashed or was killed."""
    cutoff = func.now() - timedelta(seconds=settings.worker_stale_after)
    stale = (messages.c.status == "sending") & (messages.c.locked_at < cutoff)
    error = "worker stopped while sending"
    failed = session.execute(
        update(messages)
        .where(stale, messages.c.attempts >= settings.worker_max_attempts)
        .values(status="failed", locked_at=None, last_error=error)
    ).rowcount
    requeued = session.execute(
        update(messages)
        .where(stale)
        .values(status="queued", locked_at=None, next_attempt_at=func.now(), last_error=f"{error}; retrying")
    ).rowcount
    session.commit()
    if failed or requeued:
        log.warning("recovered stale messages: %d requeued, %d failed", requeued, failed)
    return requeued + failed


class Worker:
    def __init__(
        self,
        settings: Settings,
        session_factory: sessionmaker[Session],
        providers: dict[str, Provider],
        events: EventLog,
    ):
        self.settings = settings
        self._session_factory = session_factory
        self._providers = providers
        self._events = events
        self._stop = threading.Event()

    def stop(self, *_: Any) -> None:
        self._stop.set()

    def run_once(self) -> int:
        """Claim and send one batch. Returns the number of messages claimed."""
        with self._session_factory() as session:
            jobs = claim_batch(session, self.settings.worker_batch_size)
        for index, job in enumerate(jobs):
            if self._stop.is_set():
                self._release(jobs[index:])
                break
            self.process(job)
        return len(jobs)

    def run_forever(self) -> None:
        last_stale_check = 0.0
        while not self._stop.is_set():
            HEARTBEAT_FILE.touch()
            claimed = 0
            try:
                if time.monotonic() - last_stale_check >= STALE_CHECK_INTERVAL:
                    with self._session_factory() as session:
                        requeue_stale(session, self.settings)
                    last_stale_check = time.monotonic()
                claimed = self.run_once()
            except SQLAlchemyError:
                log.exception("database error; retrying in 5 seconds")
                self._stop.wait(5)
                continue
            if claimed == 0:
                self._stop.wait(self.settings.worker_poll_interval)

    def _still_claimed(self, job: Job) -> bool:
        """Refresh the claim right before sending.

        False when the message was recovered as stale and possibly claimed again by
        another worker (that claim increments `attempts`), so it must not be sent here.
        """
        with self._session_factory() as session:
            touched = session.execute(
                update(messages)
                .where(messages.c.id == job.id, messages.c.status == "sending", messages.c.attempts == job.attempts)
                .values(locked_at=func.now())
            ).rowcount
            session.commit()
        return touched == 1

    def process(self, job: Job) -> None:
        if not self._still_claimed(job):
            log.warning("message %s was taken over by another worker; not sending it here", job.id)
            return
        provider = self._providers[job.channel]
        outbound = OutboundMessage(id=str(job.id), channel=job.channel, to=job.to_number, content=job.content)
        try:
            result = provider.send(outbound)
        except ProviderError as exc:
            self._handle_failure(job, provider.name, str(exc), exc.retryable, exc.request)
            return
        except Exception as exc:  # a bug, not a provider problem: don't retry, a resend could duplicate
            log.exception("unexpected error sending message %s", job.id)
            self._handle_failure(job, provider.name, f"internal error: {exc}", False, {})
            return

        sending = messages.c.status == "sending"
        with self._session_factory() as session:
            session.execute(
                update(messages)
                .where(messages.c.id == job.id)
                .values(
                    # A delivery event may already have arrived; never move the status backwards.
                    status=case((sending, "sent"), else_=messages.c.status),
                    last_error=case((sending, null()), else_=messages.c.last_error),
                    provider=provider.name,
                    provider_message_id=result.provider_message_id,
                    sent_at=func.coalesce(messages.c.sent_at, func.now()),
                    locked_at=None,
                )
            )
            session.commit()
        log.info("sent %s message %s to %s", job.channel, job.id, mask_phone(job.to_number))
        self._events.record(
            "sent",
            message_id=str(job.id),
            channel=job.channel,
            data={
                "provider": provider.name,
                "provider_message_id": result.provider_message_id,
                "attempt": job.attempts,
                "request": result.request,
                "response": result.response,
            },
        )

    def _handle_failure(self, job: Job, provider_name: str, error: str, retryable: bool, request: dict) -> None:
        final = not retryable or job.attempts >= self.settings.worker_max_attempts
        sending = messages.c.status == "sending"
        values: dict[str, Any] = {
            "status": case((sending, "failed" if final else "queued"), else_=messages.c.status),
            "last_error": error[:2000],
            "provider": provider_name,
            "locked_at": None,
        }
        delay = 0.0
        if not final:
            delay = backoff_seconds(job.attempts)
            values["next_attempt_at"] = func.now() + timedelta(seconds=delay)
        with self._session_factory() as session:
            session.execute(update(messages).where(messages.c.id == job.id).values(**values))
            session.commit()

        if final:
            log.warning("message %s failed permanently after %d attempt(s): %s", job.id, job.attempts, error)
        else:
            log.warning("message %s attempt %d failed, retrying in %.0fs: %s", job.id, job.attempts, delay, error)
        self._events.record(
            "send_failed" if final else "send_retry_scheduled",
            message_id=str(job.id),
            channel=job.channel,
            data={
                "provider": provider_name,
                "attempt": job.attempts,
                "error": error,
                "retry_in_seconds": round(delay),
                "request": request,
            },
        )

    def _release(self, jobs: list[Job]) -> None:
        """Give claimed but unsent messages back to the queue during shutdown."""
        with self._session_factory() as session:
            session.execute(
                update(messages)
                .where(messages.c.id.in_([job.id for job in jobs]), messages.c.status == "sending")
                .values(status="queued", locked_at=None, attempts=messages.c.attempts - 1)
            )
            session.commit()


def main() -> None:
    settings = get_settings()
    setup_logging(settings.log_level)
    events = get_event_log()
    try:
        events.ensure_indexes()
    except PyMongoError:
        log.warning("MongoDB is not reachable; continuing without event indexes")

    worker = Worker(settings, get_sessionmaker(), build_providers(settings), events)
    signal.signal(signal.SIGTERM, worker.stop)
    signal.signal(signal.SIGINT, worker.stop)
    log.info("worker started (sms=%s, whatsapp=%s)", settings.sms_provider, settings.whatsapp_provider)
    worker.run_forever()
    log.info("worker stopped")


if __name__ == "__main__":
    main()
