import ipaddress
import re
from functools import cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL

LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
HOSTNAME = re.compile(rf"^(?=.{{1,253}}$){LABEL}(?:\.{LABEL})+$")


def dns_name(host: str) -> bool:
    """A lowercase DNS name with at least one dot, such as api.example.com. IP literals are not names."""
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return bool(HOSTNAME.match(host))
    return False


class ToolSettings(BaseSettings):
    """The operator's egress allow-list for workspace-defined HTTP tools."""
    model_config = SettingsConfigDict(env_prefix="AGENTOS_", hide_input_in_errors=True)

    # Comma-separated DNS names, matched exactly. Empty means no custom HTTP tool may run.
    tool_hosts: str = ""

    @field_validator("tool_hosts")
    @classmethod
    def hostnames(cls, value: str) -> str:
        for host in filter(None, (part.strip() for part in value.split(","))):
            if not dns_name(host):
                raise ValueError("Allowed tool hosts must be lowercase DNS names with a dot, such as "
                                 "api.example.com, not IP addresses")
        return value


@cache
def tool_hosts() -> frozenset[str]:
    """Hosts that custom HTTP tools may call. Read once per process."""
    return frozenset(filter(None, (part.strip() for part in ToolSettings().tool_hosts.split(","))))


def host_list(value: str) -> frozenset[str]:
    return frozenset(filter(None, (part.strip() for part in value.split(","))))


class WebhookSettings(BaseSettings):
    """Where workers may deliver webhooks. Both lists hold exact DNS names, like AGENTOS_TOOL_HOSTS."""
    model_config = SettingsConfigDict(env_prefix="AGENTOS_", hide_input_in_errors=True)

    # Public receivers: HTTPS on port 443, and every address the name resolves to must be public.
    webhook_hosts: str = ""
    # Receivers on the operator's own network: HTTP or HTTPS on any port, and private addresses
    # are allowed. Loopback, link-local and other special addresses are refused even here.
    webhook_local_hosts: str = ""

    @field_validator("webhook_hosts", "webhook_local_hosts")
    @classmethod
    def hostnames(cls, value: str) -> str:
        for host in host_list(value):
            if not dns_name(host):
                raise ValueError("Webhook hosts must be lowercase DNS names with a dot, such as "
                                 "hooks.example.com, not IP addresses")
        return value


@cache
def webhook_hosts() -> tuple[frozenset[str], frozenset[str]]:
    """The public and local webhook hosts. A name on both lists is treated as local. Read once per process."""
    settings = WebhookSettings()
    local = host_list(settings.webhook_local_hosts)
    return host_list(settings.webhook_hosts) - local, local


class DatabaseSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="AGENTOS_", hide_input_in_errors=True)

    db_host: str = Field(min_length=1)
    db_port: int = Field(default=5432, ge=1, le=65535)
    db_name: str = Field(min_length=1)
    db_user: str = Field(min_length=1)
    db_password_file: Path

    def database_url(self) -> URL:
        password = self.db_password_file.read_text(encoding="utf-8").strip()
        if not password:
            raise ValueError("Database password file is empty")
        return URL.create(
            "postgresql+asyncpg", self.db_user, password,
            self.db_host, self.db_port, self.db_name,
        )


class Settings(DatabaseSettings):
    api_processes: int = Field(default=3, ge=1, le=8)
    token_issuer: str = "urn:agentos:local"
    token_audience: str = "agentos-api"
    token_public_key_file: Path = Path("/keys/public/issuer.pem")
    # The API seals workspace secrets to the workers' public key and can never open them.
    secrets_public_key_file: Path = Path("/keys/secrets/workspace-secrets.pub")
    redis_url: SecretStr
    health_timeout_seconds: float = Field(default=2, gt=0, le=10)
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
