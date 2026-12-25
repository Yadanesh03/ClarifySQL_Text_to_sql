"""Settings from config.toml (committed) and .env (secret)."""

import tomllib
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import AliasChoices, BaseModel, Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[2]


class DataConfig(BaseModel):
    today: date
    start: date
    seed: int
    customers: int
    vendors: int
    products: int
    orders: int
    purchase_orders: int


class DatabaseConfig(BaseModel):
    statement_timeout_ms: int
    max_rows: int


class ClarificationConfig(BaseModel):
    max_rounds: int = Field(ge=0)
    max_options: int = Field(ge=2)


class UiConfig(BaseModel):
    max_display_rows: int
    max_answer_rows: int


class ModelConfig(BaseModel):
    rpm: int = Field(gt=0)
    tpm: int = Field(gt=0)
    rpd: int = Field(gt=0)
    structured_output: bool
    temperature: float | None = None
    thinking_level: Literal["minimal", "low", "medium", "high"] | None = None


class FallbackConfig(ModelConfig):
    model: str
    switch_below: int = Field(ge=0)


class LlmConfig(BaseModel):
    model: str
    timeout_s: int
    max_attempts: int = Field(ge=1)
    models: dict[str, ModelConfig]
    fallback: FallbackConfig | None = None

    @model_validator(mode="after")
    def check_model(self):
        if self.model not in self.models:
            raise ValueError(f"llm.model is {self.model!r}, which has no [llm.models] section")
        return self


class ApiConfig(BaseModel):
    port: int


class Config(BaseModel):
    data: DataConfig
    database: DatabaseConfig
    clarification: ClarificationConfig
    ui: UiConfig
    llm: LlmConfig
    api: ApiConfig


class Secrets(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT / ".env", extra="ignore")

    database_admin_url: str
    database_readonly_url: str
    database_app_url: str
    # One key is used, the first name found. The others are never a backup: no key rotation.
    gemini_api_key: SecretStr | None = Field(
        None, validation_alias=AliasChoices("gemini_api_key", "gemini_api_2", "gemini_api"))
    groq_api_key: SecretStr | None = Field(None, validation_alias=AliasChoices("groq_api_key", "groq_api"))


@lru_cache
def get_config() -> Config:
    return Config.model_validate(tomllib.loads((ROOT / "config.toml").read_text(encoding="utf-8")))


@lru_cache
def get_secrets() -> Secrets:
    return Secrets()
