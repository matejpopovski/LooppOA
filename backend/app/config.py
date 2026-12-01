"""Runtime configuration. Every value can be overridden with an environment variable."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=(".env", "../.env"), extra="ignore")

    # --- LLM -------------------------------------------------------------
    # "anthropic" uses the Claude API; "mock" is a deterministic offline planner
    # used by tests and by the demo when no API key is configured. "auto" picks
    # anthropic when ANTHROPIC_API_KEY is set, mock otherwise.
    llm_provider: str = "auto"
    anthropic_api_key: str | None = None
    agent_model: str = "claude-opus-5-5"
    # Effort for the agent loop. Support chat is latency-sensitive; "low" keeps
    # tool chains tight. Raise to "medium" if answers get too shallow.
    agent_effort: str = "low"
    # Used when the primary model is rate limited / overloaded / timing out.
    fallback_model: str = "claude-sonnet-5-5"
    # Cheap judge for the post-answer grounding verification.
    verifier_model: str = "claude-haiku-5-5"
    verifier_enabled: bool = True
    llm_first_token_timeout_s: float = 25.0
    llm_total_timeout_s: float = 90.0
    llm_max_attempts: int = 2  # attempts per model before falling back
    max_agent_iterations: int = 8

    # --- Retrieval -----------------------------------------------------------
    kb_dir: Path = BACKEND_DIR / "kb"
    qdrant_url: str | None = None  # e.g. https://xyz.cloud.qdrant.io:6333
    qdrant_api_key: str | None = None
    qdrant_path: str | None = None  # local on-disk mode; None + no URL = in-memory
    collection: str = "kestrel_policies"
    dense_model: str = "BAAI/bge-small-en-v1.5"
    sparse_model: str = "Qdrant/bm25"
    rerank_model: str = "Xenova/ms-marco-MiniLM-L-6-v2"
    retrieval_prefetch: int = 20
    retrieval_top_k: int = 4
    # Platt-scaling params for the reranker logit and the guardrail bands.
    # Fit / chosen with eval/retrieval_eval.py (see README "Guardrails").
    platt_a: float = 0.4581
    platt_b: float = 2.8708
    confidence_high: float = 0.80
    confidence_low: float = 0.30

    # --- Server --------------------------------------------------------------
    cors_origins: str = "http://localhost:3000"
    static_dir: Path = BACKEND_DIR / "static"
    session_ttl_s: int = 60 * 60 * 6
    history_token_budget: int = 40_000

    @property
    def resolved_provider(self) -> str:
        if self.llm_provider != "auto":
            return self.llm_provider
        return "anthropic" if self.anthropic_api_key else "mock"


@lru_cache
def get_settings() -> Settings:
    return Settings()
