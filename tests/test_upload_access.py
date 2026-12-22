"""Uploaded images stay private, and blocked requests explain why."""

import io
import sys
from pathlib import Path

import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).parent.parent))

import app as flask_app


@pytest.fixture
def login(tmp_path, monkeypatch):
    folder = tmp_path / "uploads"
    (folder / "datasets" / "d1").mkdir(parents=True)
    (folder / "datasets" / "d1" / "cat.png").write_bytes(b"dataset image")
    (folder / "old.png").write_bytes(b"image from an older version")
    monkeypatch.setitem(flask_app.app.config, "UPLOAD_FOLDER", str(folder))
    monkeypatch.setitem(flask_app.app.config, "TESTING", True)
    monkeypatch.setattr(flask_app, "log_security_event", lambda *a, **k: None)
    monkeypatch.setattr(flask_app, "emit_event", lambda *a, **k: None)
    monkeypatch.setattr(
        flask_app.rate_limiter, "check", lambda *a, **k: {"allowed": True, "message": "ok"}
    )

    def client(user=None):
        c = flask_app.app.test_client()
        if user:
            with c.session_transaction() as sess:
                sess["user"] = user
        return c

    return client


@pytest.fixture
def allowed(monkeypatch):
    import integrity.checker as checker

    monkeypatch.setattr(checker, "verify_integrity", lambda: {"ok": True, "message": "ok"})
    monkeypatch.setattr(
        flask_app, "analyse_request", lambda **k: {"allowed": True, "final_risk": 0, "reason": ""}
    )


def analyze(client, **headers):
    photo = io.BytesIO()
    Image.new("RGB", (32, 32), "red").save(photo, "PNG")
    photo.seek(0)
    return client.post("/analyze", data={"image": (photo, "me.png")}, headers=headers)


def test_only_the_owner_can_open_an_uploaded_image(login, allowed, monkeypatch):
    import Detection.ml_pipeline as pipeline

    def unavailable(path):
        raise RuntimeError("no model in this test")

    monkeypatch.setattr(pipeline, "process_image", unavailable)
    alice = login("alice")
    url = analyze(alice, Accept="application/json").get_json()["selected_image_url"]
    own = alice.get(url)
    assert own.status_code == 200 and own.data.startswith(b"\x89PNG")
    assert own.headers["Cache-Control"] == "private, no-store"
    assert login().get(url).status_code == 401
    assert login("bob").get(url).status_code == 404


def test_other_files_are_never_served(login):
    alice = login("alice")
    for path in (
        "old.png",
        "datasets/d1/cat.png",
        "..%2f..%2fold.png",
        "%2e%2e/%2e%2e/datasets/d1/cat.png",
    ):
        assert alice.get("/uploads/" + path).status_code == 404, path


def test_integrity_failure_explains_the_block(login, allowed, monkeypatch):
    import integrity.checker as checker

    monkeypatch.setattr(
        checker, "verify_integrity", lambda: {"ok": False, "message": "Files changed."}
    )
    response = analyze(login("alice"), Accept="application/json")
    body = response.get_json()
    assert response.status_code == 503
    assert body["success"] is False and body["message"] == "Files changed."
    assert body["result"]["decision_reason"] == "Files changed."
    assert analyze(login("alice")).status_code == 302


def test_access_block_explains_the_block(login, allowed, monkeypatch):
    monkeypatch.setattr(
        flask_app,
        "analyse_request",
        lambda **k: {"allowed": False, "final_risk": 0.9, "reason": "Too many requests."},
    )
    response = analyze(login("alice"), Accept="application/json")
    body = response.get_json()
    assert response.status_code == 403
    assert body["success"] is False and "Too many requests." in body["message"]
    assert body["result"]["status"] == "blocked"
    assert analyze(login("alice")).status_code == 302
