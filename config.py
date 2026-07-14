"""Central settings, sourced from environment variables (.env for local dev,
container env vars in prod). Replaces the old hand-rolled load_env()/ENV dict
in app.py."""
import os
from pathlib import Path

from dotenv import load_dotenv

SCRIPT_DIR = Path(__file__).parent
load_dotenv(SCRIPT_DIR / ".env")


def _get(key, default=""):
    return os.environ.get(key, default)


# ── Object storage (MinIO / S3-compatible) ────────────────────────────────────
S3_ENDPOINT = _get("S3_ENDPOINT")
S3_ACCESS_KEY = _get("S3_ACCESS_KEY")
S3_SECRET_KEY = _get("S3_SECRET_KEY")
S3_BUCKET = _get("S3_BUCKET", "stocktool")
S3_REGION = _get("S3_REGION", "us-east-1")

# ── LLM (vLLM via HAProxy) ─────────────────────────────────────────────────────
LLM_BASE_URL = _get("LLM_BASE_URL", "http://localhost:11434/v1")
LLM_MODEL = _get("LLM_MODEL", "qwen2.5vl:7b")

# ── Database ───────────────────────────────────────────────────────────────────
DATABASE_URL = _get("DATABASE_URL", f"sqlite:///{SCRIPT_DIR / 'stocktool_dev.db'}")

# ── Celery ─────────────────────────────────────────────────────────────────────
CELERY_BROKER_URL = _get("CELERY_BROKER_URL", "redis://localhost:6379/0")
CELERY_RESULT_BACKEND = _get("CELERY_RESULT_BACKEND", CELERY_BROKER_URL)

# ── App ────────────────────────────────────────────────────────────────────────
SECRET_KEY = _get("SECRET_KEY", "dev-insecure-secret-change-me")

# ── Existing third-party keys (unchanged) ─────────────────────────────────────
DISCORD_TOKEN = _get("DISCORD_TOKEN")
DISCORD_CHANNEL_ID = _get("DISCORD_CHANNEL_ID")
DISCORD_GUILD_ID = _get("DISCORD_GUILD_ID")
DISCORD_SESSION_ID = _get("DISCORD_SESSION_ID")
PIXELBIN_API_TOKEN = _get("PIXELBIN_API_TOKEN")
PIXELBIN_ACCESS_KEY = _get("PIXELBIN_ACCESS_KEY")
CLAID_API_KEY = _get("CLAID_API_KEY")
PHOTOROOM_API_KEY = _get("PHOTOROOM_API_KEY")
