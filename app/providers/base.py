"""Provider interface shared by every SMS / WhatsApp backend."""

from dataclasses import dataclass, field
from typing import Any, Protocol

from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError, ParamValidationError


@dataclass(frozen=True)
class OutboundMessage:
    id: str
    channel: str
    to: str
    content: dict[str, Any]


@dataclass(frozen=True)
class SendResult:
    provider_message_id: str
    request: dict[str, Any] = field(default_factory=dict)
    response: dict[str, Any] = field(default_factory=dict)


class ProviderError(Exception):
    """Sending failed. `retryable` tells the worker whether trying again can help."""

    def __init__(self, message: str, *, retryable: bool, code: str | None = None, request: dict | None = None):
        super().__init__(message)
        self.retryable = retryable
        self.code = code
        self.request = request or {}


class Provider(Protocol):
    name: str

    def send(self, message: OutboundMessage) -> SendResult: ...


# boto3 retries throttling and 5xx errors itself before the worker's own retry/backoff.
BOTO_CONFIG = Config(retries={"mode": "standard", "max_attempts": 3}, connect_timeout=5, read_timeout=15)

_RETRYABLE_AWS_CODES = frozenset(
    {
        "ThrottlingException",
        "ThrottledRequestException",
        "Throttling",
        "TooManyRequestsException",
        "RequestLimitExceeded",
        "InternalServerException",
        "InternalServiceException",
        "InternalFailure",
        "ServiceUnavailable",
        "ServiceUnavailableException",
        "DependencyException",
        "RequestTimeout",
        "RequestTimeoutException",
    }
)


def provider_error_from_boto(exc: Exception, request: dict | None = None) -> ProviderError:
    if isinstance(exc, ClientError):
        error = exc.response.get("Error", {})
        code = error.get("Code", "Unknown")
        message = f"{code}: {error.get('Message', '')}".strip()
        reason = exc.response.get("Reason")
        if reason:
            message += f" (reason: {reason})"
        status = exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode") or 0
        retryable = code in _RETRYABLE_AWS_CODES or status >= 500
        return ProviderError(message, retryable=retryable, code=code, request=request)
    if isinstance(exc, ParamValidationError):
        return ProviderError(str(exc), retryable=False, code="ParamValidationError", request=request)
    if isinstance(exc, BotoCoreError):
        # Network errors, timeouts, missing credentials (e.g. instance role not attached yet).
        return ProviderError(f"{type(exc).__name__}: {exc}", retryable=True, code=type(exc).__name__, request=request)
    raise TypeError(f"not a botocore error: {exc!r}")


def response_summary(response: dict[str, Any]) -> dict[str, Any]:
    """Drop boto3's ResponseMetadata but keep the AWS request ID for support cases."""
    summary = {k: v for k, v in response.items() if k != "ResponseMetadata"}
    request_id = response.get("ResponseMetadata", {}).get("RequestId")
    if request_id:
        summary["aws_request_id"] = request_id
    return summary
