"""Load the key that signs login sessions, or create one for this machine."""

import os
import secrets
from pathlib import Path

KEY_FILE = Path(__file__).resolve().parent / "secret_key.txt"
# Anyone who knows the key can sign in as any user, and this one was public.
PUBLISHED_KEYS = {"mini-project-secret-key"}


def load_secret_key():
    key = os.environ.get("APP_SECRET_KEY", "").strip()
    if key in PUBLISHED_KEYS:
        raise RuntimeError("APP_SECRET_KEY is a published key. Set a new random one.")
    if key:
        return key
    try:
        # Creating the file fails when another process was faster.
        handle = os.open(KEY_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        key = KEY_FILE.read_text(encoding="utf-8").strip()
        if len(key) < 32:
            raise RuntimeError(f"{KEY_FILE} is damaged. Delete it and start again.") from None
        return key
    key = secrets.token_hex(32)
    with os.fdopen(handle, "w", encoding="utf-8") as file:
        file.write(key)
    return key
