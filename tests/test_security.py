"""Checks for the controls in docs/security.md."""

import csv
import io
import json
import logging
import pickle
import zipfile
from pathlib import Path

import pytest
import torch
from PIL import Image

import app as flask_app
from auth import auth_service
from telemetry.events import emit_event
from telemetry.queries import query_events
from tests.conftest import PASSWORD
from training import registry, validator

JSON = {"Accept": "application/json"}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setitem(flask_app.app.config, "TESTING", True)
    monkeypatch.setitem(flask_app.app.config, "UPLOAD_FOLDER", str(tmp_path / "uploads"))
    monkeypatch.setattr(flask_app, "DATASET_UPLOAD_DIR", tmp_path / "datasets")
    monkeypatch.setattr(flask_app, "MODEL_UPLOAD_DIR", tmp_path)
    monkeypatch.setattr(registry, "DATASET_REGISTRY_PATH", tmp_path / "datasets.json")
    monkeypatch.setattr(registry, "MODEL_REGISTRY_PATH", tmp_path / "models.json")
    monkeypatch.setattr(flask_app, "rate_limiter", flask_app.RateLimiter())
    return flask_app.app.test_client()


@pytest.fixture
def signed_in(client):
    with client.session_transaction() as sess:
        sess["user"] = "alice"
    return client


def login(client, name="alice", password=PASSWORD, **kwargs):
    return client.post("/login", json={"username": name, "password": password}, **kwargs)


def picture(size=(16, 16), kind="PNG"):
    data = io.BytesIO()
    Image.new("RGB", size, "red").save(data, kind)
    data.seek(0)
    return data


# Access control


def test_an_ownerless_dataset_is_nobodys(signed_in, tmp_path):
    folder = tmp_path / "old"
    folder.mkdir()
    (folder / "cat.png").write_bytes(b"old image")
    registry.save_dataset_metadata("old", {"dataset_dir": str(folder)})
    assert signed_in.get("/api/training/datasets/old/images/cat.png").status_code == 403
    assert signed_in.post("/api/training/start", json={"dataset_id": "old"}).status_code == 403


def test_dataset_images_cannot_leave_their_folder(signed_in, tmp_path):
    (tmp_path / "secret.txt").write_text("secret")
    (tmp_path / "set").mkdir()
    (tmp_path / "set" / "a.png").write_bytes(b"image")
    registry.save_dataset_metadata("d", {"owner": "alice", "dataset_dir": str(tmp_path / "set")})
    base = "/api/training/datasets/d/images/"
    assert signed_in.get(base + "a.png").data == b"image"
    for path in ("../secret.txt", "%2e%2e/secret.txt", f"/{tmp_path}/secret.txt"):
        assert signed_in.get(base + path).status_code in (308, 404), path


@pytest.mark.parametrize("kind", ["dataset", "model", "job"])
def test_another_users_data_is_refused(signed_in, monkeypatch, kind, tmp_path):
    from training import progress_tracker

    monkeypatch.setattr(progress_tracker, "JOB_REGISTRY_PATH", tmp_path / "jobs.json")
    registry.save_dataset_metadata("x", {"owner": "bob", "dataset_dir": str(tmp_path)})
    registry.save_model_metadata("x", {"owner": "bob", "file_path": str(tmp_path)})
    progress_tracker.init_job("x", "x", {}, owner="bob")
    path = {
        "dataset": "/api/training/datasets/x/images/a.png",
        "model": "/api/training/models/x/download",
        "job": "/api/training/jobs/x",
    }[kind]
    assert signed_in.get(path).status_code == 403
    for listing in ("datasets", "models", "jobs"):
        assert signed_in.get(f"/api/training/{listing}").get_json()[listing] == []


def test_every_data_route_needs_a_login(client):
    public = {"/", "/api/bootstrap", "/settings", "/vite.svg", "/auth/google"}
    public |= {"/auth/google/callback", "/assets/<path:filename>"}
    public |= {"/static/<path:filename>", "/sample-images/<path:filename>"}
    for rule in flask_app.app.url_map.iter_rules():
        if rule.rule in public or "GET" not in rule.methods:
            continue
        url = rule.rule
        for name in rule.arguments:
            url = url.replace(f"<path:{name}>", "x").replace(f"<{name}>", "x")
        assert client.get(url, headers=JSON).status_code == 401, rule.rule


def test_requests_from_other_sites_are_refused(client):
    for site in ("cross-site", "same-site"):
        response = login(client, headers={"Sec-Fetch-Site": site})
        assert response.status_code == 403
        assert "Set-Cookie" not in response.headers
    assert login(client, headers={"Sec-Fetch-Site": "same-origin"}).status_code == 200


def test_server_paths_stay_private(signed_in):
    registry.save_dataset_metadata("d", {"owner": "alice", "dataset_dir": "/secret/place"})
    registry.save_model_metadata("m", {"owner": "alice", "file_path": "/secret/place"})
    for name in ("datasets", "models"):
        response = signed_in.get(f"/api/training/{name}")
        assert len(response.get_json()[name]) == 1 and "/secret/place" not in response.text


def test_a_checkpoint_cannot_choose_the_baseline_file(tmp_path, monkeypatch):
    (tmp_path / "secret.json").write_text('{"centroid": [1]}')
    (tmp_path / "baselines").mkdir()
    (tmp_path / "baselines" / "mine.json").write_text('{"centroid": [2]}')
    monkeypatch.setattr(flask_app, "DRIFT_BASELINE_DIR", tmp_path / "baselines", raising=False)
    load = flask_app._load_drift_baseline
    assert load({"drift_baseline_path": str(tmp_path / "secret.json")}) is None
    assert load({"drift_baseline_path": "../secret.json"}) is None
    assert load({"drift_baseline_path": "C:\\old\\mine.json"}) == {"centroid": [2]}


# Configuration


def test_security_headers_and_cookie(client):
    response = login(client)
    cookie = response.headers["Set-Cookie"]
    assert "HttpOnly" in cookie and "SameSite=Lax" in cookie
    for path in ("/", "/api/bootstrap", "/nothing"):
        headers = client.get(path).headers
        assert headers["X-Content-Type-Options"] == "nosniff"
        assert headers["X-Frame-Options"] == "DENY"
        assert "script-src 'self';" in headers["Content-Security-Policy"]


def test_large_requests_are_refused_before_login(client):
    body = json.dumps({"username": "a", "password": "b" * 3_000_000})
    response = client.post("/login", data=body, content_type="application/json", headers=JSON)
    assert response.status_code == 413


# Login


def test_password_guessing_is_limited(client):
    for _ in range(5):
        assert login(client, "alice", "guess").status_code == 401
    assert login(client).status_code == 429
    assert login(client, "bob").status_code == 200
    # The user finds the warning in their own security log.
    events = query_events(owner="alice", event_type="access.login_throttled")["events"]
    assert len(events) == 1


def test_unknown_accounts_are_limited_the_same_way(client):
    answers = [login(client, "nobody", "guess") for _ in range(6)]
    known = [login(client, "alice", "guess") for _ in range(6)]
    assert [(r.status_code, r.get_json()) for r in answers] == [
        (r.status_code, r.get_json()) for r in known
    ]


def test_a_good_login_resets_the_limit(client):
    for _ in range(3):
        for _ in range(4):
            login(client, "alice", "guess")
        assert login(client).status_code == 200


def test_attempts_expire(monkeypatch):
    from rate_limit import service

    clock = [0.0]
    monkeypatch.setattr(service.time, "monotonic", lambda: clock[0])
    limiter = service.AttemptLimiter(2, 60)
    assert [limiter.allow("a") for _ in range(3)] == [True, True, False]
    clock[0] = 61
    assert limiter.allow("b") and list(limiter.attempts) == ["b"]
    assert limiter.allow("a")


def test_sign_ups_are_limited(client):
    codes = [client.post("/register", json={}).status_code for _ in range(21)]
    assert codes == [400] * 20 + [429]


def test_a_new_password_ends_old_sessions(client):
    login(client)
    assert client.get("/api/training/models").status_code == 200
    auth_service.set_password("alice", "another-password")
    assert client.get("/api/training/models").status_code == 401


def test_a_deleted_account_is_signed_out(signed_in):
    auth_service.USER_DB.write_text("{}")
    assert signed_in.get("/api/training/models").status_code == 401


def test_login_starts_a_clean_session(client):
    with client.session_transaction() as sess:
        sess["left"] = "over"
    login(client)
    with client.session_transaction() as sess:
        assert sess["user"] == "alice" and "left" not in sess


class Google:
    def __init__(self, **claims):
        self.claims = claims

    def authorize_access_token(self):
        return {"userinfo": self.claims}


@pytest.mark.parametrize("verified", [True, False])
def test_google_login_does_not_take_over_a_password_account(client, monkeypatch, verified):
    client.post("/register", json={"name": "M", "email": "v@example.org", "password": PASSWORD})
    client.post("/logout")
    google = Google(sub="1", email="v@example.org", email_verified=verified)
    monkeypatch.setattr(flask_app, "google_oauth", google)
    response = client.get("/auth/google/callback")
    user = client.get("/api/bootstrap").get_json()["username"]
    assert user == (None if verified else "google-1")
    assert ("email_in_use" in response.location) is verified


def test_a_damaged_account_file_gives_a_clear_error(client):
    auth_service.USER_DB.write_text("{")
    response = login(client)
    assert response.status_code == 503 and "Accounts" in response.get_json()["message"]


# Uploads


class Attack:
    """Creates a file when something unpickles it."""

    def __init__(self, target):
        self.target = target

    def __reduce__(self):
        return Path.touch, (self.target,)


@pytest.mark.parametrize("module", ["adversarial", "poisoning"])
@pytest.mark.parametrize("zipped", [True, False])
def test_detector_weights_cannot_run_code(tmp_path, module, zipped):
    import importlib

    detector = importlib.import_module(f"Detection.{module}")
    proof, weights = tmp_path / "proof", tmp_path / "weights.pt"
    if zipped:
        torch.save({"a": Attack(proof)}, weights)
    else:
        weights.write_bytes(pickle.dumps({"a": Attack(proof)}))
    assert detector._torch_load_state(weights, torch.device("cpu")) is None
    assert not proof.exists()
    torch.save({"a": torch.ones(2)}, weights)
    assert detector._torch_load_state(weights, torch.device("cpu"))["a"].sum() == 2


def checkpoint(**changes):
    return {
        "model_state_dict": {},
        "class_names": ["a"],
        "model_type": "resnet18",
        "image_size": 224,
        "num_classes": 1,
        "metrics": {},
        "created_at": "now",
        **changes,
    }


def test_checkpoints_cannot_ask_for_huge_models():
    check = validator.validate_checkpoint_structure
    assert check(checkpoint())[0]
    assert not check(checkpoint(image_size=100_000))[0]
    assert not check(checkpoint(class_names=["a"] * 50_000, num_classes=50_000))[0]


def test_compressed_checkpoints_are_measured(tmp_path, monkeypatch):
    plain, packed = tmp_path / "plain.pt", tmp_path / "packed.pt"
    torch.save(checkpoint(model_state_dict={"a": torch.zeros(1_000_000)}), plain)
    with zipfile.ZipFile(plain) as old, zipfile.ZipFile(packed, "w", zipfile.ZIP_DEFLATED) as new:
        for name in old.namelist():
            new.writestr(name, old.read(name))
    monkeypatch.setattr(validator, "MAX_MODEL_UPLOAD_BYTES", 1_000_000, raising=False)
    assert packed.stat().st_size < 100_000
    ok, message, _ = validator.safe_load_checkpoint(packed, torch.device("cpu"))
    assert not ok and "too large" in message


def test_errors_do_not_show_internals(tmp_path):
    broken = tmp_path / "broken.pt"
    broken.write_bytes(pickle.dumps({"a": Attack(tmp_path / "x")}))
    _, message, _ = validator.safe_load_checkpoint(broken, torch.device("cpu"))
    assert "pickle" not in message.lower() and "weights_only" not in message


def dataset_zip(path, extra=(), image=None):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("dataset/classes.json", '{"classes": ["cat"]}')
        archive.writestr("dataset/cat/1.png", image or picture().getvalue())
        for name, data in extra:
            archive.writestr(name, data)
    return path


def test_dataset_size_is_checked_before_unpacking(tmp_path, monkeypatch):
    monkeypatch.setattr(validator, "MAX_DATASET_EXTRACTED_BYTES", 100_000, raising=False)
    packed = dataset_zip(tmp_path / "d.zip", [("dataset/cat/2.png", b"0" * 200_000)])
    result = validator.validate_dataset_zip(packed, tmp_path / "out")
    assert "too large" in result.message and not list((tmp_path / "out").iterdir())


def test_dataset_file_count_is_checked_before_unpacking(tmp_path, monkeypatch):
    monkeypatch.setattr(validator, "MAX_IMAGE_COUNT", 2)
    extra = [(f"dataset/cat/{i}.txt", b"") for i in range(5)]
    result = validator.validate_dataset_zip(dataset_zip(tmp_path / "d.zip", extra), tmp_path / "out")
    assert "image count" in result.message and not list((tmp_path / "out").iterdir())


def test_only_the_dataset_folder_is_unpacked(tmp_path):
    packed = dataset_zip(tmp_path / "d.zip", [("__MACOSX/junk", b"x"), ("other.html", b"x")])
    assert validator.validate_dataset_zip(packed, tmp_path / "out").ok
    assert [p.name for p in (tmp_path / "out").iterdir()] == ["dataset"]


def test_other_image_formats_are_refused_whatever_the_name(tmp_path):
    from validation.image_validator import validate_image_upload
    from werkzeug.datastructures import FileStorage

    for kind, good in (("GIF", False), ("TIFF", False), ("PNG", True), ("JPEG", True)):
        upload = FileStorage(picture(kind=kind), "a.png")
        assert validate_image_upload(upload, 5_000_000)[0] is good, kind
        packed = dataset_zip(tmp_path / "d.zip", image=picture(kind=kind).getvalue())
        assert validator.validate_dataset_zip(packed, tmp_path / kind).ok is good, kind


def test_a_huge_picture_in_a_small_file_is_refused():
    from validation.image_validator import validate_image_upload
    from werkzeug.datastructures import FileStorage

    data = io.BytesIO()
    Image.new("1", (9000, 9000)).save(data, "PNG")
    assert data.tell() < 100_000
    data.seek(0)
    ok, message = validate_image_upload(FileStorage(data, "a.png"), 5_000_000)
    assert not ok and "pixels" in message


def test_an_odd_dataset_upload_is_a_clean_error(signed_in, tmp_path):
    data = bytearray(dataset_zip(tmp_path / "d.zip").read_bytes())
    # Set the "encrypted" flag in both headers of the first file.
    for signature, offset in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):
        data[data.index(signature) + offset] |= 1
    form = {"dataset": (io.BytesIO(bytes(data)), "\u65e5\u672c")}
    response = signed_in.post("/api/training/datasets", data=form)
    assert response.status_code == 400
    assert list((tmp_path / "datasets").iterdir()) == []


def test_the_client_cannot_turn_the_rate_limit_off(signed_in):
    seen = []
    flask_app.rate_limiter.check = lambda *a, **k: (
        seen.append(k.get("mode")) or {"allowed": False, "message": "no"}
    )
    signed_in.post("/analyze", data={"pipeline_mode": "training"})
    assert seen == [None]


def test_samples_are_chosen_by_name():
    name = flask_app._sample_paths()[0].name
    assert flask_app._safe_sample(name).name == name
    for bad in ("", "../app.py", f"./{name}", str(flask_app.IMAGE_DIR / name), "x\0y"):
        assert flask_app._safe_sample(bad) is None


# Bad input


@pytest.mark.parametrize(
    "change",
    [{"epochs": "many"}, {"epochs": None}, {"learning_rate": float("nan")}, {"seed": 2**80}],
)
def test_bad_training_settings_are_refused(change):
    assert not validator.validate_training_config({"model_type": "resnet18", **change})[0]


def test_bad_parameters_do_not_crash(signed_in):
    for url in (
        "/api/dashboard/activity?limit=x",
        "/api/dashboard/security-summary?limit=x",
        "/api/security/events?page=x&page_size=x",
        "/api/security/events?page=99999999999999999999",
    ):
        assert signed_in.get(url).status_code == 200, url
    assert signed_in.post("/api/training/start", json=["x"]).status_code == 400
    assert signed_in.post("/login", json=["x"]).status_code == 401


def test_a_negative_limit_does_not_mean_all(signed_in):
    for _ in range(3):
        emit_event(severity="INFO", event_type="x", source="x", title="x", owner="alice")
    activity = signed_in.get("/api/dashboard/activity?limit=-1").get_json()["activity"]
    assert len(activity) == 1


def test_a_damaged_registry_is_kept(tmp_path, monkeypatch):
    monkeypatch.setattr(registry, "DATASET_REGISTRY_PATH", tmp_path / "datasets.json")
    (tmp_path / "datasets.json").write_text('{"datasets": {"a"')
    registry.save_dataset_metadata("b", {"owner": "alice"})
    assert [d["dataset_id"] for d in registry.list_datasets()] == ["b"]
    kept = list(tmp_path.glob("datasets.json.damaged-*"))
    assert len(kept) == 1 and kept[0].read_text() == '{"datasets": {"a"'


# Logs


@pytest.fixture
def log_file(tmp_path, monkeypatch):
    from utils.logging_setup import configure_logging

    path = tmp_path / "security.log"
    root = logging.getLogger()
    monkeypatch.setattr(root, "handlers", [])
    monkeypatch.setattr(root, "level", root.level)
    configure_logging(path)
    yield path
    for handler in root.handlers:
        handler.close()


def test_user_text_cannot_forge_log_lines(log_file, capsys, client):
    name = "eve\r\nLOGIN user=admin\u2028{}"
    auth_service.USER_DB.write_text(json.dumps({name: {"password_hash": None}}))
    login(client, name, "guess")
    client.get("/x%0aLOGIN%1b[31m")
    # Loggers in other modules rely on the formatter alone.
    logging.getLogger("other").info("user=%s", name)
    lines = log_file.read_text(encoding="utf-8").splitlines()
    assert any("LOGIN_FAILED user=eve" in line for line in lines)
    assert not [line for line in lines if line.startswith(("LOGIN", "{"))]
    printed = capsys.readouterr().out
    assert "\nLOGIN" not in printed and "\x1b[31m" not in printed


def test_failed_logins_are_logged_with_a_time(log_file, client):
    login(client, "alice", "guess")
    login(client, "my-secret-password", "guess")
    text = log_file.read_text(encoding="utf-8")
    failed = [line for line in text.splitlines() if "LOGIN_FAILED" in line]
    assert len(failed) == 2 and all(line[:2] == "20" for line in failed)
    assert "user=alice" in failed[0] and "my-secret-password" not in text


def test_csv_export_has_no_formulas(signed_in):
    emit_event(
        severity="INFO", event_type="x", source="x", title="x", description="=1+1", owner="alice"
    )
    text = signed_in.get("/api/security/events/export?format=csv").text
    assert next(csv.DictReader(io.StringIO(text)))["description"] == "'=1+1"
