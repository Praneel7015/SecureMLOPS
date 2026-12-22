import json
import stat
import sys

import pytest

from auth import auth_service, secret_key


@pytest.fixture
def store(tmp_path, monkeypatch):
    path = tmp_path / "users.json"
    monkeypatch.setattr(auth_service, "USER_DB", path)
    return path


@pytest.fixture
def key_file(tmp_path, monkeypatch):
    path = tmp_path / "secret_key.txt"
    monkeypatch.setattr(secret_key, "KEY_FILE", path)
    monkeypatch.delenv("APP_SECRET_KEY", raising=False)
    return path


def test_no_account_exists_by_default(store):
    assert not auth_service.authenticate_user("person1", "secure123")[0]


def test_published_password_is_refused_until_changed(store):
    published = next(iter(auth_service.PUBLISHED_HASHES))
    record = {"password_hash": published, "display_name": "One"}
    store.write_text(json.dumps({"person1": record}))
    success, message, key = auth_service.authenticate_user("person1", "secure123")
    assert not success and key is None and "set_password person1" in message
    # A wrong guess must not reveal that the account still has the old password.
    assert auth_service.authenticate_user("person1", "guess")[1] == "Incorrect password."

    assert auth_service.set_password("person1", "a-new-password")[0]
    assert auth_service.authenticate_user("person1", "a-new-password")[0]
    assert auth_service.get_display_name("person1") == "One"
    assert not auth_service.set_password("person1", "short")[0]


def test_set_password_creates_an_account(store):
    assert auth_service.set_password("Me@example.org", "a-new-password")[0]
    assert auth_service.authenticate_user("me@example.org", "a-new-password")[0]
    assert auth_service.set_password("ME@example.org", "another-password")[0]
    assert list(json.loads(store.read_text())) == ["Me@example.org"]


def test_secret_key_is_random_and_kept(key_file):
    key = secret_key.load_secret_key()
    assert len(key) == 64 and secret_key.load_secret_key() == key
    if sys.platform != "win32":
        assert stat.S_IMODE(key_file.stat().st_mode) == 0o600
    key_file.unlink()
    assert secret_key.load_secret_key() != key
    key_file.write_text("")
    with pytest.raises(RuntimeError, match="damaged"):
        secret_key.load_secret_key()


def test_environment_key(key_file, monkeypatch):
    monkeypatch.setenv("APP_SECRET_KEY", "from-the-environment")
    assert secret_key.load_secret_key() == "from-the-environment"
    monkeypatch.setenv("APP_SECRET_KEY", "mini-project-secret-key")
    with pytest.raises(RuntimeError, match="published"):
        secret_key.load_secret_key()
    assert not key_file.exists()
