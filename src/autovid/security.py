"""Symmetric encryption for API keys and OAuth tokens stored in SQLite."""
from __future__ import annotations

import os
from functools import lru_cache

from cryptography.fernet import Fernet, InvalidToken

from .config import SECRET_KEY_FILE


@lru_cache(maxsize=1)
def _fernet() -> Fernet:
    key = os.getenv("AUTOVID_SECRET_KEY", "").strip()
    if not key:
        if SECRET_KEY_FILE.exists():
            key = SECRET_KEY_FILE.read_text().strip()
        else:
            key = Fernet.generate_key().decode()
            SECRET_KEY_FILE.write_text(key)
            try:
                os.chmod(SECRET_KEY_FILE, 0o600)
            except OSError:
                pass
    return Fernet(key.encode())


def encrypt(value: str | None) -> str | None:
    if not value:
        return None
    return _fernet().encrypt(value.encode()).decode()


def decrypt(value: str | None) -> str:
    if not value:
        return ""
    try:
        return _fernet().decrypt(value.encode()).decode()
    except InvalidToken:
        # Key changed or data corrupted — treat as "not set" so the UI asks again.
        return ""


def mask(value: str) -> str:
    if not value:
        return ""
    return value[:4] + "•" * 8 + value[-4:] if len(value) > 10 else "•" * 8
