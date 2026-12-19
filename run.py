"""Local developer entrypoint. Cloud instances run Gunicorn instead."""

import os
import secrets
from pathlib import Path

from bookshelf import create_app


def local_config():
    """Keep local favorites readable across restarts without a shared demo key."""
    if os.getenv("SECRET_KEY") or os.getenv("APP_ENV", "").lower() == "production":
        return {}
    key = Path(__file__).resolve().parent / "instance" / "session.key"
    key.parent.mkdir(mode=0o700, exist_ok=True)
    if not key.exists():
        key.touch(mode=0o600, exist_ok=False)
        key.write_bytes(secrets.token_bytes(32))
    return {"SECRET_KEY": key.read_bytes()}


if __name__ == "__main__":
    create_app(local_config()).run(host="127.0.0.1", port=8000)
