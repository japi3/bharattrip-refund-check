"""All tunable settings in one place (see spec, 'Tech').

AI settings can be overridden with environment variables (used by the hosted Space).
"""
import os
from pathlib import Path

import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_FILE = PROJECT_ROOT / "data" / "BharatTrip_Refund_Data.xlsx"
LOG_DIR = Path(os.environ.get("REFUND_LOG_DIR", PROJECT_ROOT / "logs"))

# "Days open" and waiting periods count to this date. For live use, set to today.
SNAPSHOT_DATE = pd.Timestamp("2026-06-30")

HANDOFF_GRACE_DAYS = 4      # longest Finance has taken to log a request in the data
PENDING_LIMIT_DAYS = 2      # how long Finance can sit on a refund before it is flagged
APPROVAL_THRESHOLD = 20000  # every refund above this has a named approver in the data
MATCH_WINDOW_DAYS = 21      # Part 2: how far back to look when a message has no ID



def secret(name: str) -> str | None:
    """An environment variable, else a root key in .streamlit/secrets.toml (never printed).

    Streamlit Cloud exposes its Secrets as environment variables; locally the file is used.
    """
    if os.environ.get(name):
        return os.environ[name]
    try:  # Streamlit Cloud keeps Secrets where only st.secrets can see them
        import streamlit as st
        value = st.secrets.get(name)
        if value:
            return str(value)
    except Exception:  # no Streamlit, or no secrets configured anywhere
        pass
    path = PROJECT_ROOT / ".streamlit" / "secrets.toml"
    if path.exists():
        import tomllib
        try:
            value = tomllib.loads(path.read_text(encoding="utf-8")).get(name)
        except (tomllib.TOMLDecodeError, OSError):
            return None
        return str(value) if value else None
    return None


# AI (Part 2 and the note reader). Two free backends:
#   ollama - local model on this machine, no key at all (default)
#   groq   - hosted free tier, needs a free GROQ_API_KEY (used by the public deployment)
# If REFUND_AI_BACKEND isn't set, Groq is used whenever a GROQ_API_KEY is available.
AI_BACKEND = (secret("REFUND_AI_BACKEND") or ("groq" if secret("GROQ_API_KEY") else "ollama")).lower()
GROQ_MODEL = secret("REFUND_GROQ_MODEL") or "openai/gpt-oss-120b"
MODEL_NAME = os.environ.get("REFUND_MODEL", "qwen3:4b")
OLLAMA_HOST = os.environ.get("REFUND_OLLAMA_HOST", "http://localhost:11434")
# A CPU-only server is several times slower than a laptop with a GPU
AI_TIMEOUT_SECONDS = float(os.environ.get("REFUND_AI_TIMEOUT", "120"))
AI_LOG_FILE = LOG_DIR / "ai_calls.jsonl"

SUPPORT_SHEET = "Support_Tracker"
FINANCE_SHEET = "Finance_Tracker"


def settings(snapshot=None):
    """A copy of the settings for one run, optionally with another snapshot date.

    Used instead of changing this module, so two runs (or two app users) can't clash.
    """
    from types import SimpleNamespace
    values = {k: v for k, v in globals().items() if k.isupper()}
    if snapshot is not None:
        values["SNAPSHOT_DATE"] = pd.Timestamp(snapshot).normalize()
    return SimpleNamespace(**values)
