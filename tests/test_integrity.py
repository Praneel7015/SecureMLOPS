"""The stored hashes must match the code, or the app rejects every image."""

import json

import pytest

from integrity import checker
from utils.file_hash import sha256_for_file


@pytest.fixture(autouse=True)
def no_weights(monkeypatch):
    monkeypatch.setattr(checker, "load_model", lambda: None)
    monkeypatch.setattr(checker, "loaded_with_pretrained_weights", lambda: False)


def test_committed_hashes_match_the_code():
    result = checker.verify_integrity()
    assert result["ok"], result["message"] + ". Check the changes, then run python modelinti.py."


def test_line_endings_do_not_look_like_tampering(tmp_path):
    unix, windows = tmp_path / "unix.py", tmp_path / "windows.py"
    unix.write_bytes(b"a = 1\nb = 2\n")
    windows.write_bytes(b"a = 1\r\nb = 2\r\n")
    assert sha256_for_file(unix) == sha256_for_file(windows)


def test_line_endings_in_weights_count(tmp_path):
    first, second = tmp_path / "a.pt", tmp_path / "b.pt"
    first.write_bytes(b"1\n2")
    second.write_bytes(b"1\r\n2")
    assert sha256_for_file(first) != sha256_for_file(second)


@pytest.fixture
def install(monkeypatch, tmp_path):
    """A small install with one protected file and no private weights."""
    (tmp_path / "code.py").write_text("a = 1\n", encoding="utf-8")
    config = tmp_path / "integrity.json"
    config.write_text(json.dumps({"files": {"code.py": sha256_for_file(tmp_path / "code.py")}}), encoding="utf-8")
    monkeypatch.setattr(checker, "BASE_DIR", tmp_path)
    monkeypatch.setattr(checker, "INTEGRITY_FILE", config)
    monkeypatch.setattr(checker, "LOCAL_FILE", tmp_path / "local.json", raising=False)
    return tmp_path


def test_a_changed_or_missing_file_fails(install):
    assert checker.verify_integrity()["ok"]
    (install / "code.py").write_text("a = 2\n", encoding="utf-8")
    assert checker.verify_integrity()["details"] == ["code.py"]
    (install / "code.py").unlink()
    assert checker.verify_integrity()["details"] == ["code.py"]


def test_update_accepts_the_current_files(install):
    (install / "code.py").write_text("a = 2\n", encoding="utf-8")
    checker.update_hashes()
    assert checker.verify_integrity()["ok"]


def test_private_weights_are_optional_but_protected_once_recorded(install):
    weights = install / checker.PRIVATE_WEIGHTS[0]
    weights.parent.mkdir(parents=True)
    weights.write_bytes(b"weights")
    # An install that has the files but no record of them keeps working.
    assert checker.verify_integrity()["ok"]
    checker.update_hashes()
    assert checker.verify_integrity()["ok"]
    weights.write_bytes(b"other weights")
    assert checker.verify_integrity()["details"] == [checker.PRIVATE_WEIGHTS[0]]
    weights.unlink()
    assert not checker.verify_integrity()["ok"]
    checker.update_hashes()
    assert checker.verify_integrity()["ok"] and not checker.LOCAL_FILE.exists()


def test_a_damaged_record_blocks(install):
    checker.INTEGRITY_FILE.write_text("{", encoding="utf-8")
    assert not checker.verify_integrity()["ok"]


def test_detectors_are_protected():
    names = json.loads(checker.INTEGRITY_FILE.read_text(encoding="utf-8"))["files"]
    folder = checker.BASE_DIR / "Detection"
    assert {f"Detection/{p.name}" for p in folder.glob("*.py")} <= set(names)
    assert "Detection/security_models/poisoning_detector.json" in names
