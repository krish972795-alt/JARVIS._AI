"""Configuration for standalone JARVIS Mobile (cloud/self-hosted, zero PC deps)."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Dict

APP_DIR = Path(__file__).resolve().parent
DATA_DIR = APP_DIR / "data"
USERS_DIR = DATA_DIR / "users"
USERS_FILE = DATA_DIR / "users.json"
REVOKED_TOKENS_FILE = DATA_DIR / "revoked_tokens.json"
AUTH_SECRET_FILE = DATA_DIR / ".auth_secret"
ALERTS_LOG = DATA_DIR / "security_alerts.log"
GENERATED_DIR = DATA_DIR / "images"
BUILDS_DIR = DATA_DIR / "builds"
WEB_DIR = APP_DIR / "web"
ENV_PATH = APP_DIR / ".env"

DEFAULTS: Dict[str, str] = {
    "PORT": "8080",
    "GROQ_API_KEY": "",
    "GEMINI_API_KEY": "",
    "OPENROUTER_API_KEY": "",
    "CEREBRAS_API_KEY": "",
    "MISTRAL_API_KEY": "",
    "TOGETHER_API_KEY": "",
    "HF_TOKEN": "",
    "OPENAI_API_KEY": "",
    "DEFAULT_MODEL": "openai/gpt-oss-120b",
    "DEFAULT_VOICE": "en-IN-NeerjaNeural",
    "DEFAULT_HINDI_VOICE": "hi-IN-MadhurNeural",
    "DEFAULT_LANGUAGE": "hinglish",
    "GOOGLE_CLIENT_ID": "",  # Optional Google Cloud OAuth 2.0 Web Client ID for real Google Sign-In
    "AUTH_SECRET": "",       # Optional HMAC session signing secret (auto-generated in data/.auth_secret if blank)
    "SESSION_DAYS": "30",    # Login session validity in days
    "ACCESS_PIN": "001",     # Invite PIN required on new signups / first Google login
    "TRIAL_DAYS": "2",       # 0 = no expiry; >0 = auto-expire per user after N days
    "DAILY_MSG_LIMIT": "50", # 0 = unlimited inside app (per user)
    "ADMIN_KEY": "",         # Owner secret for /api/admin/trial (extend or revoke user trials)
    "ALERT_WEBHOOK_URL": "", # Optional Discord/Webhook URL for instant tamper/security alerts
}


def load_env() -> None:
    if not ENV_PATH.exists():
        return
    try:
        for line in ENV_PATH.read_text(encoding="utf-8").splitlines():
            s = line.strip()
            if not s or s.startswith("#") or "=" not in s:
                continue
            k, v = s.split("=", 1)
            k, v = k.strip(), v.strip().strip('"').strip("'")
            if k and k not in os.environ:
                os.environ[k] = v
    except OSError:
        pass


def get_str(key: str, default: str = "") -> str:
    return os.environ.get(key, DEFAULTS.get(key, default)).strip()


def get_int(key: str, default: int = 0) -> int:
    try:
        return int(get_str(key, str(default)) or default)
    except ValueError:
        return default


def ensure_dirs() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    USERS_DIR.mkdir(parents=True, exist_ok=True)
    GENERATED_DIR.mkdir(parents=True, exist_ok=True)
    BUILDS_DIR.mkdir(parents=True, exist_ok=True)


load_env()
ensure_dirs()
