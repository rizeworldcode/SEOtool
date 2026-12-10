"""
LinkPilot Data Engine Configuration
Loaded via Pydantic Settings from environment variables or .env file.
"""
from pathlib import Path
from typing import Optional
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore"
    )

    # Master encryption key (AES-256-GCM) — must be configured via environment / .env
    LINKPILOT_MASTER_KEY: str = Field(
        default="",
        description="Master key for credential encryption (required; no insecure default)"
    )

    # Agent REST API authentication token (optional env override; server generates ephemeral token if unset)
    LINKPILOT_AGENT_API_TOKEN: str = Field(
        default="",
        description="Bearer/API token protecting /api/agent/* endpoints"
    )

    # Separate administrator token for privileged task overrides (never shares worker token)
    LINKPILOT_AGENT_ADMIN_TOKEN: str = Field(
        default="",
        description="Separate admin token required for overriding worker task ownership"
    )

    # Dedicated dashboard authentication (never shares worker/admin tokens)
    LINKPILOT_DASHBOARD_PASSWORD: str = Field(
        default="",
        description="Dedicated password for Web Dashboard login"
    )
    LINKPILOT_DASHBOARD_PASSWORD_HASH: str = Field(
        default="",
        description="Optional PBKDF2-SHA256 hash (pbkdf2_sha256$salt_hex$hash_hex) for dashboard login"
    )
    LINKPILOT_DASHBOARD_AUTH_REQUIRED: bool = Field(
        default=False,
        description="Require dashboard password login for Web UI /api/agent/* calls (always enforced in production)"
    )
    LINKPILOT_DASHBOARD_SESSION_TTL_SECONDS: int = Field(
        default=3600,
        description="Dashboard session lifetime in seconds"
    )
    LINKPILOT_ENV: str = Field(
        default="development",
        description="Runtime environment (development or production)"
    )
    LINKPILOT_TRUSTED_PROXIES: str = Field(
        default="",
        description="Comma-separated list of trusted reverse-proxy IPs allowed to supply X-Forwarded-* headers"
    )

    # Database
    DATABASE_URL: str = Field(
        default="sqlite:///./data/linkpilot.db",
        description="SQLAlchemy database connection string"
    )

    # Storage paths
    BASE_DIR: Path = Path(__file__).resolve().parent.parent.parent
    DATA_DIR: Path = Path("./data")
    RAW_DATA_DIR: Path = Path("./data/raw")
    PROCESSED_DATA_DIR: Path = Path("./data/processed")
    EXPORTS_DIR: Path = Path("./data/exports")
    MANIFESTS_DIR: Path = Path("./data/manifests")

    # Resource & Safety Limits
    MIN_DISK_FREE_MB: int = Field(default=5000, description="Minimum free disk space in MB")
    MAX_WARC_RECORD_COMPRESSED_BYTES: int = Field(default=10 * 1024 * 1024, description="10 MB compressed limit")
    MAX_WARC_PAYLOAD_DECOMPRESSED_BYTES: int = Field(default=24 * 1024 * 1024, description="24 MB decompressed limit")
    MAX_DECOMPRESSION_RATIO: float = Field(default=50.0, description="Decompression bomb ratio threshold")
    MAX_JOB_DOWNLOAD_BYTES: int = Field(default=500 * 1024 * 1024, description="500 MB per job limit")

    # Rate Limiting & Concurrency
    CDX_REQUESTS_PER_SECOND: float = Field(default=1.0, description="CDX index request rate")
    WARC_CONCURRENT_REQUESTS: int = Field(default=5, description="Max concurrent WARC byte-range fetches")
    WAYBACK_REQUESTS_PER_SECOND: float = Field(default=2.0, description="Wayback CDX request rate")

    # User Agent
    CRAWLER_USER_AGENT: str = Field(
        default="LinkPilotDataEngine/1.0 (+https://github.com/linkpilot/data-engine; bot@linkpilot.ai)",
        description="Descriptive User-Agent for all external requests"
    )


settings = Settings()
