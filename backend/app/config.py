"""Settings from config.toml (committed) and .env (secret)."""

import tomllib
from datetime import date
from functools import lru_cache
from pathlib import Path

from pydantic import BaseModel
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


class Config(BaseModel):
    data: DataConfig
    database: DatabaseConfig


class Secrets(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT / ".env", extra="ignore")

    database_admin_url: str
    database_readonly_url: str


@lru_cache
def get_config() -> Config:
    return Config.model_validate(tomllib.loads((ROOT / "config.toml").read_text(encoding="utf-8")))


@lru_cache
def get_secrets() -> Secrets:
    return Secrets()
