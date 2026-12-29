"""Shared backend connection settings for scripts and the Streamlit server."""

from os import environ
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import dotenv_values


ENV_FILE = Path(__file__).resolve().parents[1] / "environment" / ".env"


def supabase_config():
    """Prefer deployment secrets exported by Streamlit over the local .env file."""
    config = dotenv_values(ENV_FILE)
    url = (environ.get("SUPABASE_URL", config.get("SUPABASE_URL")) or "").strip().rstrip("/")
    key = (environ.get("SUPABASE_SECRET_KEY", config.get("SUPABASE_SECRET_KEY")) or "").strip()
    parsed_url = urlsplit(url)
    # The loader appends /rest/v1 itself and sends the secret key over HTTPS.
    if (
        parsed_url.scheme != "https"
        or not parsed_url.hostname
        or parsed_url.username is not None
        or parsed_url.path
        or parsed_url.query
        or parsed_url.fragment
        or not key
    ):
        raise ValueError(
            "Set SUPABASE_URL to the HTTPS project URL and provide SUPABASE_SECRET_KEY in Streamlit Secrets or environment/.env."
        )

    # Send the key in apikey. Legacy service_role JWTs also use a Bearer header.
    headers = {"apikey": key}
    if key.count(".") == 2:
        headers["Authorization"] = f"Bearer {key}"
    return f"{url}/rest/v1", headers
