"""Application configuration and runtime settings."""

from __future__ import annotations

import secrets
from pathlib import Path
from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class SmtpConfig(BaseModel):
    enabled: bool = False
    host: str = "smtp.qq.com"
    port: int = 465
    use_ssl: bool = True
    username: str = ""
    password: str = ""
    sender: str = ""
    recipients: list[str] = Field(default_factory=list)


class TelegramConfig(BaseModel):
    enabled: bool = False
    bot_token: str = ""
    chat_id: str = ""


class RuntimeSettings(BaseModel):
    adapter: str = "mock"  # "autodl_web" | "mock"
    autodl_token: str = ""
    autodl_base_url: str = "https://www.autodl.com"
    poll_interval_sec: int = Field(default=30, ge=5, le=3600)
    poll_jitter_sec: int = Field(default=5, ge=0, le=60)
    armed_poll_interval_sec: int = Field(default=4, ge=2, le=120)
    instance_sync_interval_sec: int = Field(default=25, ge=5, le=300)
    direct_connect: bool = True
    sync_key: str = Field(default_factory=lambda: secrets.token_urlsafe(18))
    smtp: SmtpConfig = Field(default_factory=SmtpConfig)
    telegram: TelegramConfig = Field(default_factory=TelegramConfig)


class EnvSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="GETGPU_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    adapter: str = "mock"
    autodl_token: str = ""
    autodl_base_url: str = "https://www.autodl.com"
    host: str = "127.0.0.1"
    port: int = 8765
    db_path: str = "data/getgpu.db"
    poll_interval_sec: int = 30
    poll_jitter_sec: int = 5
    armed_poll_interval_sec: int = 4
    instance_sync_interval_sec: int = 25
    direct_connect: bool = True

    smtp_enabled: bool = False
    smtp_host: str = "smtp.qq.com"
    smtp_port: int = 465
    smtp_use_ssl: bool = True
    smtp_username: str = ""
    smtp_password: str = ""
    smtp_from: str = ""
    smtp_to: str = ""

    tg_enabled: bool = False
    tg_bot_token: str = ""
    tg_chat_id: str = ""

    def to_runtime(self) -> RuntimeSettings:
        recipients = [
            addr.strip() for addr in self.smtp_to.split(",") if addr.strip()
        ]
        return RuntimeSettings(
            adapter=self.adapter,
            autodl_token=self.autodl_token,
            autodl_base_url=self.autodl_base_url.rstrip("/"),
            poll_interval_sec=max(5, self.poll_interval_sec),
            poll_jitter_sec=max(0, self.poll_jitter_sec),
            armed_poll_interval_sec=max(2, self.armed_poll_interval_sec),
            instance_sync_interval_sec=max(5, self.instance_sync_interval_sec),
            direct_connect=self.direct_connect,
            smtp=SmtpConfig(
                enabled=self.smtp_enabled,
                host=self.smtp_host,
                port=self.smtp_port,
                use_ssl=self.smtp_use_ssl,
                username=self.smtp_username,
                password=self.smtp_password,
                sender=self.smtp_from or self.smtp_username,
                recipients=recipients,
            ),
            telegram=TelegramConfig(
                enabled=self.tg_enabled,
                bot_token=self.tg_bot_token,
                chat_id=self.tg_chat_id,
            ),
        )

    def resolved_db_path(self) -> Path:
        path = Path(self.db_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        return path
