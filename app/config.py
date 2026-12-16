"""Runtime settings, read from environment variables (see .env.example)."""

from __future__ import annotations

import os
from dataclasses import dataclass


def _env(name: str, default: str | None = None) -> str | None:
    value = os.environ.get(name)
    return value if value not in (None, "") else default


def _env_int(name: str, default: int) -> int:
    value = _env(name)
    return int(value) if value is not None else default


def _env_temperature(default: float) -> float | None:
    """LLM_TEMPERATURE: a number, or "default" to send none (some models accept only their own)."""
    value = (os.environ.get("LLM_TEMPERATURE") or "").strip().lower()
    if not value:
        return default
    return None if value in ("default", "none") else float(value)


@dataclass(frozen=True)
class Settings:
    # Any OpenAI-compatible chat-completions endpoint that supports tool calling.
    llm_base_url: str = "https://api.openai.com/v1"
    llm_api_key: str | None = None
    llm_model: str | None = None
    llm_timeout_s: float = 60.0
    llm_temperature: float | None = 0.0  # None sends no temperature, so the provider's default applies
    llm_max_tokens: int | None = None  # cap on output tokens, including any thinking; None sends no cap

    # Workflow limits.
    max_research_steps: int = 3
    max_draft_attempts: int = 2
    evidence_top_k: int = 8
    max_evidence_docs: int = 40

    # NCBI asks E-utilities users for a contact email; an API key raises the rate limit.
    ncbi_email: str | None = None
    ncbi_api_key: str | None = None

    # Operations.
    # Where runs, traces and the review queue are stored: sqlite:///path/to/file.db (the default,
    # no server needed) or postgresql://user:password@host/database.
    database_url: str = "sqlite:///data/app.db"
    review_token: str | None = None
    rate_limit_per_minute: int = 20
    daily_question_limit: int = 0  # questions sent to the model per UTC day, all users together; 0 = no cap
    retention_days: int = 0  # delete stored questions and traces older than this many days; 0 = keep

    # Offline demo: synthetic data and a scripted model, for trying the UI without an API key.
    demo_mode: bool = False

    # "plain" runs app/agent.py; "langgraph" runs the same workflow as a LangGraph graph (app/graph.py).
    workflow: str = "plain"

    @property
    def llm_configured(self) -> bool:
        return bool(self.llm_model)

    @property
    def model_label(self) -> str:
        """The model's name as shown by the API and recorded with each run."""
        return "scripted (offline demo)" if self.demo_mode else (self.llm_model or "")

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            llm_base_url=(_env("LLM_BASE_URL") or cls.llm_base_url).rstrip("/"),
            llm_api_key=_env("LLM_API_KEY"),
            llm_model=_env("LLM_MODEL"),
            llm_timeout_s=float(_env("LLM_TIMEOUT_S") or cls.llm_timeout_s),
            llm_temperature=_env_temperature(cls.llm_temperature),
            llm_max_tokens=int(_env("LLM_MAX_TOKENS")) if _env("LLM_MAX_TOKENS") else None,
            max_research_steps=_env_int("MAX_RESEARCH_STEPS", cls.max_research_steps),
            max_draft_attempts=_env_int("MAX_DRAFT_ATTEMPTS", cls.max_draft_attempts),
            evidence_top_k=_env_int("EVIDENCE_TOP_K", cls.evidence_top_k),
            ncbi_email=_env("NCBI_EMAIL"),
            ncbi_api_key=_env("NCBI_API_KEY"),
            database_url=_env("DATABASE_URL") or cls.database_url,
            review_token=_env("REVIEW_TOKEN"),
            rate_limit_per_minute=_env_int("RATE_LIMIT_PER_MINUTE", cls.rate_limit_per_minute),
            daily_question_limit=_env_int("DAILY_QUESTION_LIMIT", cls.daily_question_limit),
            retention_days=_env_int("RETENTION_DAYS", cls.retention_days),
            demo_mode=(_env("DEMO_MODE") or "").lower() in ("1", "true", "yes"),
            workflow=(_env("WORKFLOW") or cls.workflow).lower(),
        )
