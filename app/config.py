"""Settings loaded from environment variables. See .env.example for documentation."""

from __future__ import annotations

import logging
from functools import lru_cache
from typing import Literal
from urllib.parse import quote_plus

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import URL


class Settings(BaseSettings):
    # Empty values in .env (e.g. "SMS_CONFIGURATION_SET=") fall back to the defaults below.
    model_config = SettingsConfigDict(env_ignore_empty=True, extra="ignore")

    log_level: str = "INFO"
    api_key: SecretStr

    # PostgreSQL: either DATABASE_URL or the POSTGRES_* parts.
    database_url: str | None = None
    postgres_host: str = "postgres"
    postgres_port: int = 5432
    postgres_user: str = "messaging"
    postgres_password: SecretStr = SecretStr("")
    postgres_db: str = "messaging"

    # MongoDB: either MONGO_URL or the MONGO_* parts.
    mongo_url: str | None = None
    mongo_host: str = "mongo"
    mongo_port: int = 27017
    mongo_user: str = "messaging"
    mongo_password: SecretStr = SecretStr("")
    mongo_db: str = "messaging"

    # Region used to parse numbers written without "+<country code>".
    default_country: str = "IN"

    sms_provider: Literal["aws", "console"] = "console"
    whatsapp_provider: Literal["aws", "meta", "console"] = "console"
    aws_region: str = "ap-south-1"

    sms_origination_identity: str | None = None
    sms_configuration_set: str | None = None
    sms_default_message_type: Literal["TRANSACTIONAL", "PROMOTIONAL"] = "TRANSACTIONAL"
    sms_india_entity_id: str | None = None
    sms_india_default_template_id: str | None = None
    sms_dry_run: bool = False

    whatsapp_phone_number_id: str | None = None
    whatsapp_meta_api_version: str = "v20.0"
    whatsapp_default_language: str = "en_US"

    # WHATSAPP_PROVIDER=meta: Meta's WhatsApp Cloud API directly (works with Meta's free test number).
    meta_access_token: SecretStr | None = None
    meta_phone_number_id: str | None = None
    meta_graph_api_version: str = "v23.0"
    # Delivery receipts and replies from Meta (POST /webhooks/meta).
    meta_app_secret: SecretStr | None = None  # app dashboard: App settings -> Basic -> App secret
    meta_webhook_verify_token: SecretStr | None = None  # any random text; enter the same in Meta

    sns_allowed_topic_arns: str = ""
    sns_auto_confirm: bool = True

    worker_poll_interval: float = Field(default=1.0, gt=0)
    worker_batch_size: int = Field(default=10, ge=1, le=100)
    worker_max_attempts: int = Field(default=5, ge=1)
    # Must stay well above the longest provider call (about 60 s with boto3 retries).
    worker_stale_after: int = Field(default=300, ge=120)

    @model_validator(mode="after")
    def _check_settings(self) -> Settings:
        if len(self.api_key.get_secret_value()) < 16:
            raise ValueError("API_KEY must be at least 16 characters")
        if self.whatsapp_provider == "aws" and not self.whatsapp_phone_number_id:
            raise ValueError("WHATSAPP_PHONE_NUMBER_ID is required when WHATSAPP_PROVIDER=aws")
        if self.whatsapp_provider == "meta" and not (self.meta_access_token and self.meta_phone_number_id):
            raise ValueError("META_ACCESS_TOKEN and META_PHONE_NUMBER_ID are required when WHATSAPP_PROVIDER=meta")
        return self

    @property
    def sqlalchemy_url(self) -> str | URL:
        if self.database_url:
            return self.database_url
        return URL.create(
            "postgresql+psycopg",
            username=self.postgres_user,
            password=self.postgres_password.get_secret_value(),
            host=self.postgres_host,
            port=self.postgres_port,
            database=self.postgres_db,
        )

    @property
    def mongo_uri(self) -> str:
        if self.mongo_url:
            return self.mongo_url
        user = quote_plus(self.mongo_user)
        password = quote_plus(self.mongo_password.get_secret_value())
        return f"mongodb://{user}:{password}@{self.mongo_host}:{self.mongo_port}/?authSource=admin"

    @property
    def allowed_topic_arns(self) -> frozenset[str]:
        return frozenset(arn.strip() for arn in self.sns_allowed_topic_arns.split(",") if arn.strip())


@lru_cache
def get_settings() -> Settings:
    return Settings()


def setup_logging(level: str) -> None:
    logging.basicConfig(
        level=level.upper(),
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )
