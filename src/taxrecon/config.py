"""Runtime configuration (ADR-0002: env-var driven, no secrets in code)."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="TAXRECON_",
        env_file=".env",
        extra="ignore",
        populate_by_name=True,
    )

    edition: str = "self_host"  # self_host | hosted
    env: str = "dev"  # dev | production
    log_level: str = "INFO"
    secret_key: str = Field(default="dev-only-change-me", min_length=1)
    signup_mode: str = "open"
    data_dir: Path = Path("data")
    # Unset = local SQLite file under data_dir; set for Postgres (hosted/Neon).
    database_url: str | None = Field(
        default=None,
        validation_alias=AliasChoices("DATABASE_URL", "TAXRECON_DATABASE_URL"),
    )
    # Hosted demo platform-LLM quota switches (ADR-0005); off by default.
    platform_llm_enabled: bool = False
    platform_guest_requests_per_day: int = 10
    platform_exceptions_per_request: int = 2
    # Upload/storage caps (plan 05 §11.4). Unset values follow the edition:
    # hosted 5 MB/upload and 25 MB/org; self-host 50 MB/upload, storage unlimited (0).
    limit_upload_mb: int | None = Field(
        default=None,
        ge=1,
        validation_alias=AliasChoices("LIMIT_UPLOAD_MB", "TAXRECON_LIMIT_UPLOAD_MB"),
    )
    limit_storage_per_org_mb: int | None = Field(
        default=None,
        ge=0,
        validation_alias=AliasChoices(
            "LIMIT_STORAGE_PER_ORG_MB", "TAXRECON_LIMIT_STORAGE_PER_ORG_MB"
        ),
    )
    # Invoice lines accepted per uploaded file (plan 05 §11.4): hosted 5,000,
    # self-host 20,000. Enforced when the run pipeline parses the stored bytes.
    limit_lines_per_upload: int | None = Field(
        default=None,
        ge=1,
        validation_alias=AliasChoices("LIMIT_LINES_PER_UPLOAD", "TAXRECON_LIMIT_LINES_PER_UPLOAD"),
    )

    @property
    def upload_limit_mb(self) -> int:
        if self.limit_upload_mb is not None:
            return self.limit_upload_mb
        return 5 if self.edition == "hosted" else 50

    @property
    def lines_per_upload_limit(self) -> int:
        if self.limit_lines_per_upload is not None:
            return self.limit_lines_per_upload
        return 5_000 if self.edition == "hosted" else 20_000

    @property
    def storage_limit_mb(self) -> int:
        if self.limit_storage_per_org_mb is not None:
            return self.limit_storage_per_org_mb
        return 25 if self.edition == "hosted" else 0

    @property
    def max_upload_bytes(self) -> int:
        return self.upload_limit_mb * 1024 * 1024

    @property
    def max_storage_bytes(self) -> int | None:
        limit_mb = self.storage_limit_mb
        return limit_mb * 1024 * 1024 if limit_mb > 0 else None


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
