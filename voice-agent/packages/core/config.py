"""Settings shared by the agent worker, the API and the scripts."""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[2]

# Name the API dispatches to and the worker registers under.
DISPATCH_NAME = "sales-agent"
MINDCARE_DISPATCH_NAME = "mindcare-voice-agent"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT / ".env", extra="ignore")

    livekit_url: str = ""
    livekit_api_key: str = ""
    livekit_api_secret: str = ""
    sarvam_api_key: str = ""
    gemini_api_key: str = ""

    company_name: str = "Acme Cloud"
    agent_name: str = "MindCare Buddy"
    product_description: str = (
        "a cloud-based billing and invoicing platform for small businesses"
    )

    llm_model: str = "gemini-3.5-flash-lite"
    gemini_model: str | None = None
    llm_max_tokens: int = 300
    stt_model: str = "saaras:v4"
    stt_mode: str = "codemix"
    tts_model: str = "bulbul:v4-flash"
    tts_speaker: str = "simran_enhi_customer"
    endpointing_min_delay: float = 0.07
    interruption_min_duration: float = 0.5
    max_call_seconds: int = 600

    web_origin: str = "http://localhost:5000"
    api_url: str = "http://127.0.0.1:8000"

    knowledge_db: Path = ROOT / "data" / "knowledge.db"
    embedding_model: str = "intfloat/multilingual-e5-large"
    # Passages less similar than this are ignored. Calibrate with scripts.eval_retrieval.
    retrieval_min_score: float = 0.78
    retrieval_timeout: float = 0.8

    leads_db: Path = ROOT / "data" / "leads.db"
    analysis_model: str = "gemini-3.5-flash-lite"
    # Monthly price of the cheapest plan, used to judge whether a budget fits.
    min_monthly_budget_inr: int = 499
    memory_window: int = 12  # recent messages sent word for word

    # MindCare integration settings
    mindcare_mode: str = "mindcare"
    mindcare_api_base_url: str = "http://127.0.0.1:5000"
    mindcare_service_token: str = ""
    mindcare_api_timeout: float = 2.5
    mindcare_api_retries: int = 1
    mindcare_memory_limit: int = 8
    mindcare_session_max_seconds: int = 600
    mindcare_allowed_agent_modes: str = "child_buddy,parent_buddy"
    mindcare_store_raw_audio: bool = False
    mindcare_transcript_retention_days: int = 30
    rate_limit_per_minute: int = 60

    # Optional, local-only child-mode speech emotion recognition
    ser_enabled: bool = False
    ser_model_id: str = "superb/wav2vec2-base-superb-er"
    ser_model_revision: str = "441a7599c3b22107314dcbd9166621c5c83f2cc5"
    ser_device: Literal["auto", "cpu", "cuda"] = "cpu"
    ser_timeout_seconds: float = Field(default=2.0, gt=0.0, le=30.0)
    ser_min_audio_duration_ms: int = Field(default=1200, gt=0, le=30000)
    ser_max_audio_duration_ms: int = Field(default=8000, gt=0, le=30000)
    ser_min_confidence: float = Field(default=0.55, ge=0.0, le=1.0)

    @model_validator(mode="after")
    def validate_ser_audio_window(self) -> "Settings":
        if self.ser_min_audio_duration_ms >= self.ser_max_audio_duration_ms:
            raise ValueError("SER_MIN_AUDIO_DURATION_MS must be below SER_MAX_AUDIO_DURATION_MS.")
        return self

    def require(self, *names: str) -> None:
        """Fail at startup, naming every missing variable."""
        missing = [name.upper() for name in names if not getattr(self, name)]
        if missing:
            raise SystemExit(
                f"Missing settings: {', '.join(missing)}. "
                f"Copy .env.example to .env and fill them in."
            )


@lru_cache
def get_settings() -> Settings:
    return Settings()
