"""Provider that only logs messages. Used for local runs and tests; nothing is sent."""

import logging
import uuid

from app.phone import mask_phone
from app.providers.base import OutboundMessage, SendResult

log = logging.getLogger(__name__)


class ConsoleProvider:
    def __init__(self, channel: str):
        self.channel = channel
        self.name = f"console_{channel}"

    def send(self, message: OutboundMessage) -> SendResult:
        content = message.content
        preview = content.get("text") or f"template {content.get('template', {}).get('name')}"
        log.info("[console] %s to %s: %s", self.channel, mask_phone(message.to), preview[:160])
        return SendResult(
            provider_message_id=f"console-{uuid.uuid4()}",
            request={"to": message.to, "content": content},
            response={"console": True},
        )
