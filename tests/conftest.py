"""Tests use their own accounts and event log, never the real ones."""

import json
import sys
from pathlib import Path

import pytest
from werkzeug.security import generate_password_hash

sys.path.insert(0, str(Path(__file__).parent.parent))

import app as flask_app
from auth import auth_service
from drift import baseline_manager
from telemetry import event_store

PASSWORD = "a-test-password"  # noqa: S105
_HASH = generate_password_hash(PASSWORD)


@pytest.fixture(autouse=True)
def test_accounts(tmp_path_factory, monkeypatch):
    folder = tmp_path_factory.mktemp("accounts")
    users = {name: {"password_hash": _HASH} for name in ("person1", "alice", "bob")}
    (folder / "users.json").write_text(json.dumps(users))
    monkeypatch.setattr(auth_service, "USER_DB", folder / "users.json")
    monkeypatch.setattr(event_store, "_db_path", folder / "events.db")
    monkeypatch.setattr(baseline_manager, "DRIFT_BASELINE_DIR", folder)
    flask_app.login_limiter.attempts.clear()
    flask_app.register_limiter.attempts.clear()
