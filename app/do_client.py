"""Klien untuk DigitalOcean Serverless Inference (OpenAI-compatible)."""
from __future__ import annotations

from openai import OpenAI

from . import config

_client: OpenAI | None = None


def get_client() -> OpenAI:
    """Kembalikan singleton OpenAI client yang menunjuk ke endpoint DigitalOcean."""
    global _client
    if _client is None:
        _client = OpenAI(
            base_url=config.DO_BASE_URL,
            api_key=config.MODEL_ACCESS_KEY,
        )
    return _client
