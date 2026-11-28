"""Application settings, read from environment variables and `.env`."""

import logging
from functools import lru_cache
from pathlib import Path

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    database_url: str = "sqlite:///data/sponsorlens.db"
    data_dir: Path = Path("data")
    # How many downloaded register CSVs to keep in data/raw (the DB keeps the full history).
    raw_keep: int = 14

    anthropic_api_key: SecretStr | None = None
    anthropic_model: str = "claude-sonnet-5-5"
    # low | medium | high | xhigh | max. Medium suits multi-step tool use on Sonnet 5.5.
    anthropic_effort: str = "medium"
    agent_max_steps: int = 8

    # Public web app
    rate_limit_per_minute: int = 3
    rate_limit_per_day: int = 20
    global_checks_per_day: int = 300  # caps API spend across all visitors
    max_concurrent_checks: int = 4
    max_advert_chars: int = 20_000
    # Only enable behind a reverse proxy you control (e.g. the host's load balancer).
    trust_proxy_headers: bool = False
    companies_house_api_key: SecretStr | None = None

    @property
    def raw_dir(self) -> Path:
        return self.data_dir / "raw"

    @property
    def anthropic_key(self) -> str | None:
        """The Anthropic API key, or None if unset, blank, or clearly not an Anthropic key."""
        value = self.anthropic_api_key.get_secret_value().strip() if self.anthropic_api_key else ""
        if not value:
            return None
        if not value.startswith("sk-ant-"):
            logging.getLogger(__name__).warning(
                "ANTHROPIC_API_KEY doesn't start with 'sk-ant-', so it isn't an Anthropic key; "
                "the AI checker is treated as not configured"
            )
            return None
        return value

    @property
    def companies_house_key(self) -> str | None:
        value = (
            self.companies_house_api_key.get_secret_value().strip()
            if self.companies_house_api_key
            else ""
        )
        return value or None


@lru_cache
def get_settings() -> Settings:
    return Settings()
