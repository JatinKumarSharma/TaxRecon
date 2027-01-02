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
    # Env names follow plan 05 A15.2 (no TAXRECON_ prefix) and also accept the
    # prefixed form.
    platform_llm_enabled: bool = Field(
        default=False,
        validation_alias=AliasChoices("PLATFORM_LLM_ENABLED", "TAXRECON_PLATFORM_LLM_ENABLED"),
    )
    platform_llm_provider: str = Field(
        default="groq",
        validation_alias=AliasChoices("PLATFORM_LLM_PROVIDER", "TAXRECON_PLATFORM_LLM_PROVIDER"),
    )
    platform_llm_model: str = Field(
        default="gpt-oss-120b",
        validation_alias=AliasChoices("PLATFORM_LLM_MODEL", "TAXRECON_PLATFORM_LLM_MODEL"),
    )
    platform_daily_calls: int = Field(
        default=60,
        ge=0,
        validation_alias=AliasChoices("PLATFORM_DAILY_CALLS", "TAXRECON_PLATFORM_DAILY_CALLS"),
    )
    platform_daily_tokens: int = Field(
        default=180_000,
        ge=0,
        validation_alias=AliasChoices("PLATFORM_DAILY_TOKENS", "TAXRECON_PLATFORM_DAILY_TOKENS"),
    )
    platform_per_org_monthly: int = Field(
        default=10,
        ge=0,
        validation_alias=AliasChoices(
            "PLATFORM_PER_ORG_MONTHLY", "TAXRECON_PLATFORM_PER_ORG_MONTHLY"
        ),
    )
    platform_per_guest_daily: int = Field(
        default=1,
        ge=0,
        validation_alias=AliasChoices(
            "PLATFORM_PER_GUEST_DAILY",
            "PLATFORM_GUEST_REQUESTS_PER_DAY",
            "TAXRECON_PLATFORM_PER_GUEST_DAILY",
        ),
    )
    platform_exceptions_per_request: int = Field(
        default=2,
        ge=1,
        validation_alias=AliasChoices(
            "PLATFORM_EXCEPTIONS_PER_REQUEST", "TAXRECON_PLATFORM_EXCEPTIONS_PER_REQUEST"
        ),
    )
    platform_rpm: int = Field(
        default=8,
        ge=1,
        validation_alias=AliasChoices("PLATFORM_RPM", "TAXRECON_PLATFORM_RPM"),
    )
    platform_max_inflight: int = Field(
        default=3,
        ge=1,
        validation_alias=AliasChoices("PLATFORM_MAX_INFLIGHT", "TAXRECON_PLATFORM_MAX_INFLIGHT"),
    )
    platform_max_output_tokens: int = Field(
        default=700,
        ge=1,
        validation_alias=AliasChoices(
            "PLATFORM_MAX_OUTPUT_TOKENS", "TAXRECON_PLATFORM_MAX_OUTPUT_TOKENS"
        ),
    )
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
    # Local model runtime (self-host only; doc 04 §4). Names follow the
    # env contract in plan 05 §15.2 without the TAXRECON_ prefix, and the
    # prefixed form is accepted too.
    ollama_base_url: str = Field(
        default="http://127.0.0.1:11434",
        validation_alias=AliasChoices("OLLAMA_BASE_URL", "TAXRECON_OLLAMA_BASE_URL"),
    )
    ollama_allowed_hosts: str = Field(
        default="",
        validation_alias=AliasChoices("OLLAMA_ALLOWED_HOSTS", "TAXRECON_OLLAMA_ALLOWED_HOSTS"),
    )
    openai_compat_allowlist: str = Field(
        default="",
        validation_alias=AliasChoices(
            "OPENAI_COMPAT_ALLOWLIST", "TAXRECON_OPENAI_COMPAT_ALLOWLIST"
        ),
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

    @property
    def ollama_allowed_hosts_list(self) -> tuple[str, ...]:
        return tuple(part.strip() for part in self.ollama_allowed_hosts.split(",") if part.strip())

    @property
    def openai_compat_allowlist_list(self) -> tuple[str, ...]:
        return tuple(
            part.strip() for part in self.openai_compat_allowlist.split(",") if part.strip()
        )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
