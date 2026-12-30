"""Application configuration and default policy loader."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

BACKEND_DIR = Path(__file__).resolve().parent.parent
PROJECT_ROOT = BACKEND_DIR.parent
ENV_FILE = PROJECT_ROOT / ".env"
DEFAULT_POLICY_PATH = BACKEND_DIR / "config" / "default_policy.json"
DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"
DEFAULT_CORS_ORIGINS = "http://localhost:5173,http://127.0.0.1:5173"

load_dotenv(dotenv_path=ENV_FILE)


def parse_cors_origins(raw: str | None) -> tuple[str, ...]:
    """Parse a comma-separated CORS_ORIGINS string into a normalized tuple."""
    source = raw if raw is not None and raw.strip() else DEFAULT_CORS_ORIGINS
    origins = tuple(item.strip() for item in source.split(",") if item.strip())
    return origins or ("http://localhost:5173", "http://127.0.0.1:5173")


def normalize_database_url(url: str) -> str:
    """Normalize PostgreSQL URLs to use the psycopg v3 SQLAlchemy dialect."""
    cleaned = url.strip()
    if not cleaned:
        raise ValueError("DATABASE_URL is empty or not configured.")
    if cleaned.startswith("postgres://"):
        return "postgresql+psycopg://" + cleaned[len("postgres://") :]
    if cleaned.startswith("postgresql://"):
        return "postgresql+psycopg://" + cleaned[len("postgresql://") :]
    return cleaned


def load_default_policy(path: Path = DEFAULT_POLICY_PATH) -> dict[str, Any]:
    """Load credit policy JSON using Decimal for numeric thresholds (no floats)."""
    raw_text = path.read_text(encoding="utf-8")
    return json.loads(raw_text, parse_float=Decimal)


@dataclass(frozen=True)
class Settings:
    database_url: str
    policy_path: Path = DEFAULT_POLICY_PATH
    cors_origins: tuple[str, ...] = ("http://localhost:5173", "http://127.0.0.1:5173")
    gemini_api_key: str | None = None
    gemini_model: str = DEFAULT_GEMINI_MODEL


def get_settings() -> Settings:
    """Build application settings from environment variables."""
    raw_db_url = os.getenv("DATABASE_URL", "")
    raw_cors_origins = os.getenv("CORS_ORIGINS")
    raw_gemini_key = os.getenv("GEMINI_API_KEY", "").strip() or None
    raw_gemini_model = os.getenv("GEMINI_MODEL", DEFAULT_GEMINI_MODEL).strip() or DEFAULT_GEMINI_MODEL
    return Settings(
        database_url=normalize_database_url(raw_db_url),
        policy_path=DEFAULT_POLICY_PATH,
        cors_origins=parse_cors_origins(raw_cors_origins),
        gemini_api_key=raw_gemini_key,
        gemini_model=raw_gemini_model,
    )


settings = get_settings()
default_policy = load_default_policy(settings.policy_path)
