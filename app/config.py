"""Konfigurasi aplikasi, dibaca dari environment variables."""
import os
from pathlib import Path

from dotenv import load_dotenv

# Muat variabel dari file .env jika ada
load_dotenv()

# Root proyek (folder yang berisi folder app/)
PROJECT_ROOT = Path(__file__).resolve().parent.parent

# --- DigitalOcean Inference ---
MODEL_ACCESS_KEY = os.environ.get("MODEL_ACCESS_KEY", "")
DO_BASE_URL = os.environ.get("DO_BASE_URL", "https://inference.do-ai.run/v1")
DO_MODEL = os.environ.get("DO_MODEL", "openai-gpt-4o")

# --- Workspace tempat agent bekerja ---
_workspace_name = os.environ.get("WORKSPACE_DIR", "workspace")
WORKSPACE_DIR = (PROJECT_ROOT / _workspace_name).resolve()
WORKSPACE_DIR.mkdir(parents=True, exist_ok=True)

# Batas keamanan untuk eksekusi perintah (detik)
COMMAND_TIMEOUT = int(os.environ.get("COMMAND_TIMEOUT", "30"))


def is_configured() -> bool:
    """True jika API key sudah diisi."""
    return bool(MODEL_ACCESS_KEY)
