"""WhatsApp directly through Meta's WhatsApp Cloud API (graph.facebook.com).

Works with the free test number Meta gives every developer app (up to 5 recipient numbers).
"""

from typing import Any

import httpx

from app.config import Settings
from app.providers.aws_whatsapp import build_whatsapp_payload
from app.providers.base import OutboundMessage, ProviderError, SendResult

GRAPH_URL = "https://graph.facebook.com"

# Meta error codes for rate limits and temporary problems; anything else is permanent.
_RETRYABLE_META_CODES = frozenset({1, 2, 4, 80007, 130429, 131000, 131016, 131048, 131056, 133004})


class MetaWhatsAppProvider:
    name = "meta_whatsapp"

    def __init__(self, settings: Settings, client: httpx.Client | None = None):
        self._token = settings.meta_access_token.get_secret_value() if settings.meta_access_token else ""
        self._url = f"{GRAPH_URL}/{settings.meta_graph_api_version}/{settings.meta_phone_number_id}/messages"
        self._client = client or httpx.Client(timeout=15.0)

    def send(self, message: OutboundMessage) -> SendResult:
        payload = build_whatsapp_payload(message.to, message.content, callback_data=message.id)
        try:
            response = self._client.post(self._url, json=payload, headers={"Authorization": f"Bearer {self._token}"})
        except httpx.HTTPError as exc:
            raise ProviderError(f"{type(exc).__name__}: {exc}", retryable=True, code=type(exc).__name__, request=payload) from exc

        try:
            body: dict[str, Any] = response.json()
        except ValueError:
            body = {}
        if response.status_code >= 400 or "error" in body:
            raise self._error(response, body, payload)

        messages = body.get("messages") or []
        if not messages or not messages[0].get("id"):
            # Accepted without an ID: do not retry, it could send twice.
            raise ProviderError(f"unexpected response from Meta: {response.text[:300]}", retryable=False, request=payload)
        return SendResult(provider_message_id=messages[0]["id"], request=payload, response=body)

    @staticmethod
    def _error(response: httpx.Response, body: dict[str, Any], payload: dict[str, Any]) -> ProviderError:
        error = body.get("error") or {}
        code = error.get("code")
        text = f"Meta error {code or response.status_code}: {error.get('message') or response.text[:300]}"
        details = (error.get("error_data") or {}).get("details")
        if details:
            text += f" ({details})"
        retryable = response.status_code == 429 or response.status_code >= 500 or code in _RETRYABLE_META_CODES
        return ProviderError(text, retryable=retryable, code=str(code or response.status_code), request=payload)
