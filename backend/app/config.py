"""Application settings. Every value comes from the environment (or Secret Manager via env)."""

from __future__ import annotations

from functools import lru_cache
from typing import Annotated, Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # --- runtime -------------------------------------------------------------
    env: Literal["local", "staging", "prod", "test"] = "local"
    log_level: str = "INFO"
    # OpenTelemetry traces: one span per conversation, per turn and per tool/model step. "gcp" exports to
    # Cloud Trace (Cloud Run), "console" prints spans (local debugging), "none" disables the SDK entirely.
    trace_exporter: Literal["none", "console", "gcp"] = "none"
    trace_sample_ratio: float = Field(default=1.0, ge=0.0, le=1.0)
    timezone: str = "Asia/Kolkata"

    # --- HRMS ----------------------------------------------------------------
    mock_hrms: bool = True
    hrms_base_url: str = "https://staging.app.ziantrix.com/api/v1"
    hrms_tenant_slug: str = ""
    hrms_tenant_id: str = ""
    hrms_timeout_s: float = 10.0
    hrms_max_retries: int = 2
    hrms_write_source: str = "voice_agent"
    hrms_write_note: str = "Filed via Ziantrix VoiceHR"

    # --- Gemini Live on Vertex AI -------------------------------------------
    google_cloud_project: str = ""
    gemini_location: str = "asia-south1"
    gemini_live_model: str = "gemini-3.8-live"
    gemini_voice: str = "Kore"
    gemini_live_enabled: bool = True
    # VAD tuned for noisy shop floors (see docs/ARCHITECTURE.md#vad)
    vad_start_sensitivity: Literal["LOW", "HIGH"] = "HIGH"  # browser AEC + noise suppression already clean the input
    vad_end_sensitivity: Literal["LOW", "HIGH"] = "LOW"
    vad_prefix_padding_ms: int = 200
    vad_silence_duration_ms: int = 500
    live_explicit_vad_signal: bool = True  # server sends end-of-speech signals (used for latency only)
    # Session resumption makes Google keep the session's context (including audio) for up to 24 h so a
    # dropped connection can continue seamlessly. Off by default (privacy by default, zero data retention):
    # a reconnect then starts a fresh Live session seeded with a short summary of the conversation.
    live_session_resumption: bool = False
    context_trigger_tokens: int = 32000
    context_target_tokens: int = 16000

    # --- Grounding (Vertex AI Search / Gemini Enterprise) --------------------
    vertex_search_serving_config: str = ""  # full servingConfigs/... resource path; empty = HRMS fallback
    vertex_search_location: str = "global"
    vertex_search_mode: Literal["extractive", "summary"] = "extractive"  # summary = Gemini summary in search (+3-5 s)

    # --- Security ------------------------------------------------------------
    session_secret: SecretStr = SecretStr("dev-insecure-change-me-dev-insecure-change-me")
    session_cookie_name: str = "vhr_session"
    session_ttl_s: int = 8 * 3600
    cookie_secure: bool = False
    frontend_origins: Annotated[list[str], NoDecode] = Field(default_factory=lambda: ["http://localhost:4000"])
    ws_ticket_ttl_s: int = 30
    public_ws_url: str = ""  # e.g. wss://voicehr-backend-xyz.a.run.app ; empty = same origin as the page
    max_voice_session_s: int = 15 * 60
    rate_limit_ws_per_min: int = 6
    rate_limit_login_per_min: int = 10
    rate_limit_tool_calls_per_min: int = 60
    hash_salt: SecretStr = SecretStr("dev-salt")

    # --- Privacy (docs/PRIVACY.md) ---------------------------------------------
    privacy_notice_version: str = "2026-12-05"  # bump when what we collect or why changes; the UI re-shows it
    privacy_contact: str = ""  # grievance officer / DPO contact shown to users (DPDP Rule 9, GDPR Art. 13)
    privacy_controller: str = ""  # the employer acting as data fiduciary / controller, shown in the notice
    audit_retention_days: int = Field(400, ge=365)  # DPDP Rules 6(1)(e) and 8(3): at least one year
    log_region: str = "asia-south1"  # where the log bucket lives (infra/setup_gcp.sh)

    # --- Confirmation --------------------------------------------------------
    pending_action_ttl_s: int = 90
    # Second opinion on replies the yes/no word rules cannot place (docs/ARCHITECTURE.md, confirmation).
    confirm_classifier: Literal["gemini", "off"] = "gemini"
    confirm_classifier_model: str = "gemini-3.5-flash-lite"  # available in asia-south1, same region as Live
    confirm_classifier_timeout_s: float = Field(2.5, gt=0, le=10)

    @field_validator("frontend_origins", mode="before")
    @classmethod
    def _split_origins(cls, v: object) -> object:
        if isinstance(v, str):
            s = v.strip()
            if s.startswith("["):
                import json

                return json.loads(s)
            return [o.strip() for o in s.split(",") if o.strip()]
        return v

    @model_validator(mode="after")
    def _production_secrets(self) -> Settings:
        """Refuse to start a staging/prod deployment on the built-in development secrets."""
        if self.env in ("staging", "prod"):
            secret = self.session_secret.get_secret_value()
            if secret.startswith("dev-insecure") or len(secret) < 32:
                raise ValueError("SESSION_SECRET must be set (32+ chars) outside local development")
            if self.hash_salt.get_secret_value() == "dev-salt":
                raise ValueError("HASH_SALT must be set outside local development")
        return self

    @property
    def is_production(self) -> bool:
        return self.env in ("staging", "prod")


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
