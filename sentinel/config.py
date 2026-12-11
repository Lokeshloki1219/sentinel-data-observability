"""
Sentinel — Environment configuration loader.

Reads .env file and provides typed access to all configuration values.
"""

from __future__ import annotations

import os
import subprocess
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path

from dotenv import load_dotenv

# The project root is the repository that holds this package; .env lives there.
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(_PROJECT_ROOT / ".env")


class Config:
    """Centralised configuration."""

    # API Keys
    ANTHROPIC_API_KEY: str = os.getenv("ANTHROPIC_API_KEY", "")
    ANTHROPIC_MODEL: str = os.getenv("ANTHROPIC_MODEL", "claude-sonnet-4-6")
    # "claude" (default, what published numbers use) or "gemini" (free tier, development only)
    LLM_PROVIDER: str = os.getenv("SENTINEL_LLM_PROVIDER", "claude").strip().lower()
    GEMINI_API_KEY: str = os.getenv("GEMINI_API_KEY", "")
    GEMINI_MODEL: str = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")

    # Routing
    SLACK_WEBHOOK_URL: str = os.getenv("SLACK_WEBHOOK_URL", "")

    # Database
    DB_URL: str = (lambda p: p if p == ":memory:" or Path(p).is_absolute() else str(_PROJECT_ROOT / p))(
        os.getenv("SENTINEL_DB_URL", "data/sentinel.duckdb"))  # relative → project root, not the cwd

    # Environment
    ENV: str = os.getenv("SENTINEL_ENV", "dev")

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
    PROJECT_ROOT: Path = _PROJECT_ROOT
    DATA_DIR: Path = _PROJECT_ROOT / "data"
    INTENT_DIR: Path = Path(__file__).resolve().parent / "intent" / "datasets"  # shipped with the package
    # Memory belongs to a DB file (as its incidents do): the default DB keeps chroma_data/, any
    # other keeps <db>.chroma next to it, so the dashboard and scripts/live.py share it and a
    # copy of a DB elsewhere (e.g. a scratch copy for --fault tests) never writes into the original's.
    CHROMA_DIR: Path = (_PROJECT_ROOT / "chroma_data"
                        if DB_URL == ":memory:" or Path(DB_URL) == _PROJECT_ROOT / "data" / "sentinel.duckdb"
                        else Path(DB_URL).with_suffix(".chroma"))

    @staticmethod
    @lru_cache(maxsize=1)
    def code_version() -> str:
        """Return current git SHA; stub if not in a git repo."""
        try:
            sha = subprocess.check_output(
                ["git", "rev-parse", "HEAD"],
                cwd=str(_PROJECT_ROOT),
                stderr=subprocess.DEVNULL,
            )
            return sha.decode().strip()[:12]
        except Exception:
            return "unknown"


config = Config()
