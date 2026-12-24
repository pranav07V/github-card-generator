"""Shared process setup. Import this before anything that opens a network connection."""
import os

import truststore
from dotenv import load_dotenv

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

load_dotenv(os.path.join(BASE_DIR, ".env"))

# Verify TLS against the operating system's certificate store. Antivirus and
# corporate proxies that scan HTTPS install their root certificate there, and
# Python's bundled list does not know about it.
truststore.inject_into_ssl()


def _secret(name: str) -> str:
    """Read a credential, treating .env.example placeholders as unset."""
    value = os.getenv(name, "").strip()
    return "" if value.lower().startswith("your_") else value


def github_token() -> str:
    return _secret("GITHUB_TOKEN")


def gemini_api_key() -> str:
    return _secret("GOOGLE_API_KEY") or _secret("GEMINI_API_KEY")


def gemini_configured() -> bool:
    use_vertex = os.getenv("GOOGLE_GENAI_USE_VERTEXAI", "").strip().lower() in ("true", "1")
    return bool(_secret("GOOGLE_CLOUD_PROJECT")) if use_vertex else bool(gemini_api_key())
