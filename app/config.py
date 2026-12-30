"""Typed application settings with fail-closed production guards."""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
  """Runtime configuration loaded from environment variables and optional .env."""

  model_config = SettingsConfigDict(
      env_file=".env",
      env_file_encoding="utf-8",
      extra="ignore",
  )

  app_env: Literal["development", "test", "production"] = "development"
  auth_mode: Literal["google_oauth", "dev_local"] = "dev_local"
  public_base_url: str = "http://localhost:8080"
  allowed_email_domains: str = ""
  allowed_emails: str = ""

  google_cloud_project: str = ""
  google_cloud_location: str = "global"
  google_cloud_agent_engine_location: str = "us-central1"
  agent_engine_id: str = ""
  firestore_database: str = "milewise"

  sqlite_db_path: str = "data/milewise.db"
  session_db_url: str = "sqlite+aiosqlite:///data/sessions.db"

  ledger_backend: Literal["sqlite", "firestore"] = "sqlite"
  session_backend: Literal["sqlite", "vertex"] = "sqlite"
  memory_backend: Literal["in_memory", "sqlite", "vertex"] = "in_memory"

  flash_model: str = "gemini-3.8-flash"
  pro_model: str = "gemini-3.1-pro-preview"

  milewise_session_secret: str = ""
  google_oauth_client_id: str = ""
  google_oauth_secret: str = ""

  pdf_max_bytes: int = 5 * 1024 * 1024
  pdf_max_pages: int = 25
  default_timezone: str = "America/Los_Angeles"

  @model_validator(mode="after")
  def _validate_fail_closed_prod(self) -> Settings:
    """Reject insecure development defaults when APP_ENV is production."""
    if self.app_env == "production":
      if self.auth_mode != "google_oauth":
        raise ValueError("AUTH_MODE must be 'google_oauth' when APP_ENV='production'.")
      if len(self.milewise_session_secret.strip()) < 16:
        raise ValueError(
            "MILEWISE_SESSION_SECRET (>=16 chars) is required when APP_ENV='production'."
        )
    return self

  @property
  def allowed_domain_set(self) -> frozenset[str]:
    """Return normalized lowercase set of allowed OAuth email domains."""
    return frozenset(
        part.strip().lower()
        for part in self.allowed_email_domains.split(",")
        if part.strip()
    )

  @property
  def allowed_email_set(self) -> frozenset[str]:
    """Return normalized lowercase set of allowed OAuth email addresses."""
    return frozenset(
        part.strip().lower()
        for part in self.allowed_emails.split(",")
        if part.strip()
    )


@lru_cache(maxsize=8)
def get_settings() -> Settings:
  """Return cached Settings instance."""
  return Settings()
