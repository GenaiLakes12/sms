"""Picks the provider for each channel from SMS_PROVIDER / WHATSAPP_PROVIDER.

To add another vendor (Twilio, MSG91, ...), write a class with a `name` attribute and a
`send(OutboundMessage) -> SendResult` method, then select it here.
"""

from app.config import Settings
from app.providers.base import OutboundMessage, Provider, ProviderError, SendResult
from app.providers.console import ConsoleProvider


def build_providers(settings: Settings) -> dict[str, Provider]:
    providers: dict[str, Provider] = {}

    if settings.sms_provider == "aws":
        from app.providers.aws_sms import AwsSmsProvider

        providers["sms"] = AwsSmsProvider(settings)
    else:
        providers["sms"] = ConsoleProvider("sms")

    if settings.whatsapp_provider == "aws":
        from app.providers.aws_whatsapp import AwsWhatsAppProvider

        providers["whatsapp"] = AwsWhatsAppProvider(settings)
    elif settings.whatsapp_provider == "meta":
        from app.providers.meta_whatsapp import MetaWhatsAppProvider

        providers["whatsapp"] = MetaWhatsAppProvider(settings)
    else:
        providers["whatsapp"] = ConsoleProvider("whatsapp")

    return providers


__all__ = ["OutboundMessage", "Provider", "ProviderError", "SendResult", "build_providers"]
