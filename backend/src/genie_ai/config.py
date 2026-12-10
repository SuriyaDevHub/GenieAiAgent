"""Application settings, loaded from environment variables (prefix GENIE_) and an optional .env file.

The same build runs in dev, UAT and PROD; only these settings differ.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="GENIE_", env_file=".env", extra="ignore")

    # Comma-free origins for the dev UI; the built UI is served by the API itself in UAT/PROD.
    cors_origins: list[str] = ["http://localhost:5173"]

    # ── Environment ────────────────────────────────────────────────────────────
    env: Literal["dev", "uat", "prod"] = "dev"
    app_version: str = "0.1.0"
    database_url: str = "sqlite:///./data/genie_ai.db"
    data_dir: Path = Path("./data")
    keep_raw_uploads: bool = False  # raw Jira CSVs contain PII – deleted after processing by default

    # ── TLS for outbound calls (internal CA bundle path, or verify on/off) ─────
    verify_tls: bool = True
    ca_bundle: str | None = None

    # ── AI platform authentication (see genie_ai/ai_auth.py) ──────────────────────
    # none | static | openam | openam_dsp  (openam_dsp = OpenAM login → DSP token per model → OpenAI call)
    ai_auth_mode: Literal["none", "static", "openam", "openam_dsp"] = "none"
    ai_api_key: SecretStr | None = None
    ai_token_header: str = "Authorization"
    ai_token_prefix: str = "Bearer "
    # Extra headers on every model call; values may use {use_case_id} and {model}. JSON in the env var.
    ai_extra_headers: dict[str, str] = {}

    # Step 1 – OpenAM login (service account)
    openam_auth_url: str = ""
    openam_username: str = ""
    openam_password: SecretStr | None = None
    openam_token_field: str = "tokenId"
    openam_token_ttl_s: int = 3000

    # Step 2 – DSP Auth token service
    dsp_token_url: str = ""
    dsp_method: Literal["POST", "GET"] = "POST"
    dsp_params_in: Literal["json", "form", "headers", "query"] = "json"
    dsp_use_case_id: str = ""
    dsp_user_id: str = ""  # service account user id
    dsp_key: SecretStr | None = None  # service account key – service environment / credential store only
    dsp_field_use_case_id: str = "useCaseId"
    dsp_field_model: str = "modelName"
    dsp_field_user_id: str = "userId"
    dsp_field_key: str = "apiKey"
    # How the OpenAM token is passed to the DSP service: header | cookie | body | none
    dsp_openam_token_in: Literal["header", "cookie", "body", "none"] = "cookie"
    dsp_openam_token_name: str = "iPlanetDirectoryPro"
    dsp_openam_token_prefix: str = ""
    dsp_token_field: str = "access_token"  # dotted path allowed, e.g. data.token
    dsp_expires_field: str = "expires_in"  # seconds, or absolute epoch; blank = use dsp_token_ttl_s
    dsp_token_ttl_s: int = 1800

    # ── Embeddings ─────────────────────────────────────────────────────────────
    # local_hash   – deterministic offline embedding for development and tests ONLY
    # openai       – OpenAI-compatible REST:  {base_url}/embeddings
    # azure_openai – Azure style: {base_url}/openai/deployments/{model}/embeddings?api-version=…
    embedding_provider: Literal["local_hash", "openai", "azure_openai"] = "local_hash"
    embedding_base_url: str = ""
    embedding_model: str = "text-embedding-3-small"
    embedding_dimensions: int = 1536
    embedding_api_version: str = "2024-02-01"
    embedding_batch_size: int = 64
    embedding_timeout_s: float = 30.0
    embedding_max_retries: int = 4
    embedding_price_per_1m_tokens: float = 0.02  # set to the platform's real price

    # ── Knowledge base preprocessing ───────────────────────────────────────────
    kb_doc_max_chars: int = 1200  # ≈ 300 tokens per ticket document
    kb_include_statuses: list[str] = ["Resolved", "Closed", "Done"]
    kb_require_resolution_text: bool = True

    # ── Retrieval ──────────────────────────────────────────────────────────────
    retrieval_top_k: int = 5
    similarity_threshold: float = 0.75
    high_confidence_threshold: float = 0.85

    # ── Object storage (S3 mailbox) ───────────────────────────────────────────
    # local = folder under data_dir/objectstore (dev/tests) · s3 = AWS S3 (UAT/PROD, IAM role / profile credentials)
    storage_backend: Literal["local", "s3"] = "local"
    s3_bucket: str = ""
    s3_prefix: str = ""  # e.g. "uat/" when UAT and PROD share a bucket
    s3_region: str | None = None
    s3_endpoint_url: str | None = None

    # ── Intake ────────────────────────────────────────────────────────────────
    intake_enabled: bool = False  # start the background pollers with the API
    intake_poll_interval_s: int = 20
    intake_max_log_bytes: int = 10 * 1024 * 1024  # larger logs: only the last part is analysed
    intake_max_attempts: int = 3
    intake_log_fallback_enabled: bool = False  # also triage end-of-run logs under logs/ (no GenieGuard)
    intake_log_prefix: str = "logs/"
    intake_log_lookback_h: int = 24

    # ── Triage ────────────────────────────────────────────────────────────────
    config_dir: Path = Path(__file__).resolve().parents[2] / "config"  # rules.yaml, dependencies.yaml
    correlation_window_min: int = 15
    correlation_min_failures: int = 3
    correlation_min_users: int = 2
    auto_rerun_enabled: bool = True  # kill switch

    # ── LLM (diagnosis) ───────────────────────────────────────────────────────
    llm_provider: Literal["none", "openai"] = "none"
    llm_base_url: str = ""  # blank = embedding_base_url
    llm_model: str = "gpt-4o-mini"
    llm_temperature: float = 0.1
    llm_max_input_tokens: int = 3000
    llm_max_output_tokens: int = 450
    llm_json_mode: bool = True  # send response_format=json_object
    llm_timeout_s: float = 60.0
    llm_min_confidence: float = 0.5
    llm_price_in_per_1m: float = 1.0
    llm_price_out_per_1m: float = 1.2
    llm_daily_token_cap: int = 200_000

    # ── Rerun safety: log messages that mean the bot started writing to ICON (per task) ─
    write_step_markers: list[str] = ["Creating ICON record", "Saving to ICON", "Submitting"]

    # ── Masking ────────────────────────────────────────────────────────────────
    masking_internal_domains: list[str] = ["corp", "internal", "intra", "local", "lan"]

    # ── Parsing ────────────────────────────────────────────────────────────────
    library_namespaces: list[str] = [
        "System.", "Microsoft.", "TestStack.White.", "Newtonsoft.", "OpenQA.", "Castle.", "NLog.", "log4net.",
    ]

    @property
    def index_dir(self) -> Path:
        return self.data_dir / "index"

    @property
    def uploads_dir(self) -> Path:
        return self.data_dir / "uploads"

    def safety_check(self) -> None:
        """Refuse obviously wrong combinations before the service starts."""
        db = self.database_url.lower()
        if self.env == "uat" and "prod" in db:
            raise RuntimeError("UAT instance is configured with a PROD database")
        if self.env == "prod" and "uat" in db:
            raise RuntimeError("PROD instance is configured with a UAT database")
        if self.env == "prod" and self.embedding_provider == "local_hash":
            raise RuntimeError("local_hash embeddings are for development only – configure the AI platform")


@lru_cache
def get_settings() -> Settings:
    return Settings()
