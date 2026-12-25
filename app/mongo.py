"""MongoDB: an append-only log of provider calls, delivery events and inbound messages.

PostgreSQL is the source of truth for message status. Writes here are best effort,
so a MongoDB outage never blocks sending.
"""

import logging
from datetime import UTC, datetime
from functools import lru_cache
from typing import Any

from pymongo import ASCENDING, DESCENDING, MongoClient
from pymongo.database import Database
from pymongo.errors import PyMongoError

from app.config import get_settings

log = logging.getLogger(__name__)


@lru_cache
def get_mongo_client() -> MongoClient:
    return MongoClient(
        get_settings().mongo_uri,
        serverSelectionTimeoutMS=3000,
        tz_aware=True,
        appname="awsmessage-service",
    )


def get_mongo_db() -> Database:
    return get_mongo_client()[get_settings().mongo_db]


class EventLog:
    def __init__(self, db: Database):
        self._events = db["message_events"]
        self._inbound = db["inbound_messages"]

    def ensure_indexes(self) -> None:
        self._events.create_index([("message_id", ASCENDING), ("created_at", ASCENDING)])
        self._events.create_index([("kind", ASCENDING), ("created_at", DESCENDING)])
        self._inbound.create_index([("from", ASCENDING), ("created_at", DESCENDING)])

    def record(
        self,
        kind: str,
        *,
        message_id: str | None = None,
        channel: str | None = None,
        data: dict[str, Any] | None = None,
    ) -> None:
        doc = {
            "kind": kind,
            "message_id": message_id,
            "channel": channel,
            "data": data or {},
            "created_at": datetime.now(UTC),
        }
        try:
            self._events.insert_one(doc)
        except PyMongoError:
            log.warning("could not write '%s' event to MongoDB", kind, exc_info=True)

    def record_inbound(self, *, channel: str, from_number: str, message_type: str | None, text: str | None, raw: dict) -> None:
        doc = {
            "channel": channel,
            "from": from_number,
            "type": message_type,
            "text": text,
            "raw": raw,
            "created_at": datetime.now(UTC),
        }
        try:
            self._inbound.insert_one(doc)
        except PyMongoError:
            log.warning("could not write inbound message to MongoDB", exc_info=True)

    def list_for_message(self, message_id: str, limit: int = 200) -> list[dict[str, Any]]:
        cursor = self._events.find({"message_id": message_id}).sort("created_at", ASCENDING).limit(limit)
        return list(cursor)


def get_event_log() -> EventLog:
    return EventLog(get_mongo_db())
