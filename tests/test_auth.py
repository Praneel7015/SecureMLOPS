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
    assert auth_service.authenticate_user("person1", "guess")[1] == auth_service.LOGIN_FAILED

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


def test_every_failed_login_gives_the_same_answer(store, monkeypatch):
    auth_service.set_password("person1", "a-new-password")
    auth_service.upsert_google_user("g1", "g@example.org", "G", email_verified=True)
    checked = []
    real = auth_service.check_password_hash
    monkeypatch.setattr(
        auth_service, "check_password_hash", lambda *a: checked.append(a) or real(*a)
    )
    answers = {
        auth_service.authenticate_user(name, "a-wrong-password")
        for name in ("person1", "g@example.org", "nobody@example.org")
    }
    assert len(answers) == 1
    # A password is always checked, or the time would give the answer away.
    assert len(checked) == 3


def test_google_never_opens_an_account_that_registration_created(store):
    assert auth_service.register_user("Mallory", "victim@example.org", "their-password")[0]
    args = ("google-1", "Victim@example.org", "Victim")
    assert auth_service.upsert_google_user(*args, email_verified=True) is None
    record = json.loads(store.read_text())["victim@example.org"]
    assert record["google_id"] is None
    # The owner of the password is not locked out.
    assert auth_service.authenticate_user("victim@example.org", "their-password")[0]


def test_google_account_is_found_again(store):
    key = auth_service.upsert_google_user("g1", "a@example.org", "A", email_verified=True)
    assert key == "a@example.org"
    assert auth_service.upsert_google_user("g1", "new@example.org", "A", email_verified=True) == key
    assert not auth_service.register_user("B", "a@example.org", "their-password")[0]


def test_unverified_google_email_is_ignored(store):
    key = auth_service.upsert_google_user("g1", "victim@example.org", "A", email_verified=False)
    assert key == "google-g1" and auth_service.get_user(key)["email"] is None
    assert auth_service.register_user("Victim", "victim@example.org", "their-password")[0]


@pytest.mark.parametrize("content", ['{"person1": {"pass', "", "[]", "\ufeff{}"])
def test_damaged_account_file_is_never_replaced(store, content):
    store.write_text(content, encoding="utf-8")
    with pytest.raises(auth_service.UserStoreError):
        auth_service.register_user("A", "a@example.org", "a-new-password")
    with pytest.raises(auth_service.UserStoreError):
        auth_service.authenticate_user("person1", "a-new-password")
    assert store.read_text(encoding="utf-8") == content


def test_a_crash_while_saving_keeps_the_old_accounts(store, monkeypatch):
    auth_service.set_password("person1", "a-new-password")
    before = store.read_text()

    def crash(users, file, **kwargs):
        file.write('{"pers')
        raise OSError("disk full")

    monkeypatch.setattr(auth_service.json, "dump", crash)
    monkeypatch.setattr(auth_service.json, "dumps", lambda *a, **k: '{"pers')
    with pytest.raises(OSError, match="disk full"):
        auth_service.set_password("person1", "another-password")
    assert store.read_text() == before
    assert [p.name for p in store.parent.iterdir()] == ["users.json"]


@pytest.mark.parametrize("email", ["a@b\nforged@line", "a b@example.org", "@", "a@" + "b" * 300])
def test_bad_emails_are_refused(store, email):
    assert not auth_service.register_user("A", email, "a-new-password")[0]
