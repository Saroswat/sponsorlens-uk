"""Application settings, read from environment variables and `.env`."""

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
    companies_house_api_key: SecretStr | None = None

    @property
    def raw_dir(self) -> Path:
        return self.data_dir / "raw"


@lru_cache
def get_settings() -> Settings:
    return Settings()
