"""Echelon authentication service.

Backs a simple JSON user store (auth/users.json). Supports:
  - email/password registration + login (login by email OR username/key)
  - Google OAuth accounts, found by google_id only

Records are keyed by a stable identifier (email for new accounts, legacy
username for pre-existing ones) and carry:
  password_hash | display_name | email | role | google_id | created_at | session_token
"""

import json
import os
import secrets
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path

from werkzeug.security import check_password_hash, generate_password_hash

USER_DB = Path(__file__).resolve().parent / "users.json"
_LOCK = threading.RLock()

EMAIL_MAX = 254
PASSWORD_MIN = 8
# The repository once published these hashes with their passwords.
PUBLISHED_HASHES = {
    "scrypt:32768:8:1$g9wmHXrJQlwrvkT8$348c25f1d1b61af10ada7bd29ec57f59"
    "6acd54aa6d1fcd36b15fda7490eb1401b496913863eb895952354fbc464ac2f2"
    "d9e05c61fa3d0dda57b19c3ba47722bd",
}
LOGIN_FAILED = (
    "Email or password is incorrect. If you signed up with Google, continue with Google."
)
# Checked when an account does not exist, so that the answer takes as long.
_UNUSED_HASH = generate_password_hash(secrets.token_hex(16))


class UserStoreError(RuntimeError):
    """The account file cannot be read. Nothing may be saved over it."""


# ── store helpers ─────────────────────────────────────────────────────────────

def _load() -> dict:
    with _LOCK:
        try:
            users = json.loads(USER_DB.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as exc:
            raise UserStoreError(f"{USER_DB} cannot be read. Repair or restore it.") from exc
    if not isinstance(users, dict):
        raise UserStoreError(f"{USER_DB} is damaged. Repair or restore it.")
    return users


def _save(users: dict) -> None:
    """Replace the file in one step, so a crash cannot leave half of it."""
    handle, name = tempfile.mkstemp(dir=USER_DB.parent, prefix="users.json.")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as file:
            json.dump(users, file, indent=2)
            file.flush()
            os.fsync(file.fileno())
        os.replace(name, USER_DB)
    except BaseException:
        Path(name).unlink(missing_ok=True)
        raise


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _is_email(text: str) -> bool:
    name, _, domain = text.partition("@")
    plain = text.isprintable() and " " not in text and "@" not in domain
    return bool(name and domain) and plain and len(text) <= EMAIL_MAX


def _find_by_email(users: dict, email: str):
    """Return (key, record) for a matching email, or (None, None)."""
    email = (email or "").strip().lower()
    if not email:
        return None, None
    for key, record in users.items():
        if str(record.get("email", "")).strip().lower() == email:
            return key, record
        if key.strip().lower() == email:
            return key, record
    return None, None


def _find_by_google_id(users: dict, google_id: str):
    for key, record in users.items():
        if record.get("google_id") and record["google_id"] == google_id:
            return key, record
    return None, None


# ── public API ────────────────────────────────────────────────────────────────

def find_account(identifier):
    """Return the key of the account with this user name or email, or None."""
    users = _load()
    return identifier if identifier in users else _find_by_email(users, identifier)[0]


def authenticate_user(identifier, password):
    """Authenticate by username/key OR email + password."""
    if not identifier or not password:
        return False, "Email and password are required.", None

    key = find_account(identifier)
    stored = (get_user(key) or {}).get("password_hash")
    # The same answer for every failure does not reveal which accounts exist.
    if not check_password_hash(stored or _UNUSED_HASH, password) or not stored:
        return False, LOGIN_FAILED, None

    if stored in PUBLISHED_HASHES:
        return (
            False,
            f"This password is public. Set a new one with: python -m auth.set_password {key}",
            None,
        )

    return True, "Authenticated", key


def register_user(name, email, password):
    """Create a new email/password account. Returns (ok, message, key)."""
    name = (name or "").strip()
    email = (email or "").strip().lower()

    if not name:
        return False, "Please enter your name.", None
    if not _is_email(email):
        return False, "Please enter a valid email address.", None
    if len(password or "") < PASSWORD_MIN:
        return False, f"Password must be at least {PASSWORD_MIN} characters.", None

    with _LOCK:
        users = _load()
        existing_key, _ = _find_by_email(users, email)
        if existing_key is not None:
            return False, "Could not create this account. If you already have one, sign in.", None

        users[email] = {
            "password_hash": generate_password_hash(password),
            "display_name": name,
            "email": email,
            "role": "user",
            "google_id": None,
            "created_at": _now(),
            "session_token": secrets.token_hex(8),
        }
        _save(users)

    return True, "Account created.", email


def set_password(key, password):
    """Set the password of an account, or create the account."""
    key = (key or "").strip()
    if not key:
        return False, "Please enter a user name."
    if len(password or "") < PASSWORD_MIN:
        return False, f"Password must be at least {PASSWORD_MIN} characters."
    with _LOCK:
        users = _load()
        if key not in users:
            key = _find_by_email(users, key)[0] or key
        record = users.setdefault(
            key,
            {
                "display_name": key,
                "email": key.lower() if "@" in key else None,
                "role": "user",
                "google_id": None,
                "created_at": _now(),
            },
        )
        record["password_hash"] = generate_password_hash(password)
        # Ends every login session that started with the old password.
        record["session_token"] = secrets.token_hex(8)
        _save(users)
    return True, f"Password saved for {key}."


def upsert_google_user(google_id, email, name, email_verified=False):
    """Find or create the account of a Google identity. Returns its key.

    Returns None when another account already uses the email. Registration does
    not verify emails, so that account may belong to someone else.
    """
    email = (email or "").strip().lower() if email_verified else ""
    name = (name or "").strip() or (email.split("@")[0] if email else "Member")

    with _LOCK:
        users = _load()

        key, _ = _find_by_google_id(users, google_id)
        if key is not None:
            return key
        if _find_by_email(users, email)[0] is not None:
            return None

        new_key = email or f"google-{google_id}"
        users[new_key] = {
            "password_hash": None,
            "display_name": name,
            "email": email or None,
            "role": "user",
            "google_id": google_id,
            "created_at": _now(),
            "session_token": secrets.token_hex(8),
        }
        _save(users)
        return new_key


def get_user(key):
    """Return the record for a session key (or None)."""
    if not key:
        return None
    return _load().get(key)


def get_display_name(key):
    record = get_user(key)
    if not record:
        return key
    return record.get("display_name") or record.get("email") or key
