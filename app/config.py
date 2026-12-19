"""Application configuration loaded from environment variables."""

import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


def _as_bool(value: str | None, default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


GEMINI_API_KEY: str = os.getenv("GEMINI_API_KEY", "")
GEMINI_CHAT_MODEL: str = os.getenv("GEMINI_CHAT_MODEL", "gemini-helium")
GEMINI_LIVE_MODEL: str = os.getenv("GEMINI_LIVE_MODEL", "gemini-4-live")
HOSPITAL_NAME: str = os.getenv(
    "HOSPITAL_NAME", "Sahyadri Multi-Specialty Hospital, Pune"
)
ENABLE_TELEPHONY: bool = _as_bool(os.getenv("ENABLE_TELEPHONY"), default=False)
ENABLE_WHATSAPP: bool = _as_bool(os.getenv("ENABLE_WHATSAPP"), default=False)
GOOGLE_CALENDAR_ENABLED: bool = _as_bool(
    os.getenv("GOOGLE_CALENDAR_ENABLED"), default=False
)
ENABLE_FIREBASE: bool = _as_bool(os.getenv("ENABLE_FIREBASE"), default=False)
FIREBASE_PROJECT_ID: str = os.getenv(
    "FIREBASE_PROJECT_ID", "geminisprints26pnq-4852"
).strip()
FIREBASE_WEB_API_KEY: str = os.getenv("FIREBASE_WEB_API_KEY", "").strip()
FIREBASE_CREDENTIALS_PATH: str = os.getenv("FIREBASE_CREDENTIALS_PATH", "").strip()
DEMO_SEED_HISTORY: bool = _as_bool(os.getenv("DEMO_SEED_HISTORY"), default=True)
DEMO_TODAY: str = os.getenv("DEMO_TODAY", "").strip()
HOSPITAL_ADMIN_USER: str = os.getenv("HOSPITAL_ADMIN_USER", "admin").strip() or "admin"
HOSPITAL_ADMIN_PASS: str = os.getenv("HOSPITAL_ADMIN_PASS", "admin")
HOSPITAL_SESSION_SECRET: str = (
    os.getenv("HOSPITAL_SESSION_SECRET", "").strip()
    or "gavion-vaani-hospital-session-secret-2026"
)
HOSPITAL_SESSION_MAX_AGE: int = 7 * 24 * 60 * 60
SEED_DATA_PATH: Path = BASE_DIR / "data" / "seed_data.json"
USER_HISTORY_PATH: Path = BASE_DIR / "data" / "user_history.json"

