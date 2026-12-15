"""
Sentinel — Environment configuration loader.

Reads .env file and provides typed access to all configuration values.
"""

from __future__ import annotations

import os
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv

# Sentinel's home holds .env, data/ and memory: $SENTINEL_HOME, else the folder Sentinel runs from.
_HOME = Path(os.getenv("SENTINEL_HOME") or Path.cwd()).resolve()
load_dotenv(_HOME / ".env")



class Config:
    """Centralised configuration."""

    # LLM reports: a user sets provider, model and key. Provider is "claude" (default, what
    # published numbers use), "gemini" (free tier, development only), or an OpenAI-style API:
    # openai, azure, groq, openrouter, ollama, vllm (SENTINEL_LLM_BASE_URL overrides its address).
    LLM_PROVIDER: str = os.getenv("SENTINEL_LLM_PROVIDER", "claude").strip().lower()
    LLM_MODEL: str = os.getenv("SENTINEL_LLM_MODEL", "")      # empty: the provider's default below
    LLM_API_KEY: str = os.getenv("SENTINEL_LLM_API_KEY", "")  # empty: the provider's own key below
    LLM_BASE_URL: str = os.getenv("SENTINEL_LLM_BASE_URL", "")
    # Provider-specific names, still read when the SENTINEL_LLM_* ones are empty.
    ANTHROPIC_API_KEY: str = os.getenv("ANTHROPIC_API_KEY", "")
    ANTHROPIC_MODEL: str = os.getenv("ANTHROPIC_MODEL", "claude-sonnet-4-6")
    GEMINI_API_KEY: str = os.getenv("GEMINI_API_KEY", "")
    GEMINI_MODEL: str = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")

    # Routing
    SLACK_WEBHOOK_URL: str = os.getenv("SLACK_WEBHOOK_URL", "")
    WEB_URL: str = os.getenv("SENTINEL_WEB_URL", "")  # where the web app is reached; Slack links to it

    # Database
    # A DuckDB file (relative → Sentinel's home) or a postgresql:// URL.
    DB_URL: str = (lambda p: p if p == ":memory:" or "://" in p or Path(p).is_absolute() else str(_HOME / p))(
        os.getenv("SENTINEL_DB_URL", "data/sentinel.duckdb"))

    # dbt models are read whole into pandas: a model over either cap is skipped (a low "too large"
    # warning on it), so the rest of the run is still recorded.
    # observe-dbt's warehouse when --warehouse is left out: a URL with a password belongs here,
    # not on the command line (shell history, the process list and task logs keep that).
    WAREHOUSE_URL: str = os.getenv("SENTINEL_WAREHOUSE_URL", "")
    DBT_MAX_ROWS: int = int(os.getenv("SENTINEL_DBT_MAX_ROWS", "5000000"))
    BIGQUERY_MAX_BYTES: int = int(os.getenv("SENTINEL_BIGQUERY_MAX_BYTES", str(10 * 10**9)))

    # Detection defaults
    BASELINE_WINDOW: int = 30           # N past runs for rolling baseline
    MIN_BASELINE: int = 5               # min history before statistical checks fire
    DEBOUNCE_RUNS: int = 2              # consecutive anomalous runs to escalate low/medium
    AUTO_RESOLVE_K: int = 3             # K runs to confirm fix
    MEMORY_TOP_K: int = 5               # similar incidents to retrieve
    # Chroma's default L2 distance on unit vectors (0 = identical, 2 = orthogonal);
    # past incidents farther than this are noise, not precedent.
    MEMORY_MAX_DISTANCE: float = float(os.getenv("MEMORY_MAX_DISTANCE", "1.2"))
    LLM_MAX_TOKENS: int = 4000
    LLM_TIMEOUT_SECONDS: float = 60.0
    SNOOZE_HOURS: int = 24              # snoozed incidents re-surface after this
    SUPPRESSION_TTL_DAYS: int = 30      # not_a_problem rules expire after this
    SUPPRESSION_MARGIN: float = 1.5     # rule tolerates deviations up to 1.5x the dismissed one
    ESCALATION_FACTOR: float = 2.0      # a tracked symptom this much worse gets a new incident

    # PaySim time axis: `step` is an hourly index. We anchor it to a fixed
    # epoch so a batch's business event-time (and therefore freshness) can be
    # derived deterministically from the data itself.
    STEP_EPOCH: datetime = datetime(2024, 1, 1, tzinfo=timezone.utc)

    # Paths
    HOME: Path = _HOME
    DATA_DIR: Path = _HOME / "data"
    INTENT_DIR: Path = Path(__file__).resolve().parent / "intent" / "datasets"  # shipped with the package
    # Memory belongs to a DB file (as its incidents do): the default DB (and a Postgres store) keeps chroma_data/, any
    # other keeps <db>.chroma next to it, so the dashboard and `sentinel try` share it and a
    # copy of a DB elsewhere (e.g. a scratch copy for --fault tests) never writes into the original's.
    CHROMA_DIR: Path = (_HOME / "chroma_data"
                        if DB_URL == ":memory:" or "://" in DB_URL
                        or Path(DB_URL) == _HOME / "data" / "sentinel.duckdb"
                        else Path(DB_URL).with_suffix(".chroma"))


config = Config()
