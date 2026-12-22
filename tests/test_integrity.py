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
    assert result["ok"], result["message"] + ". Run python modelinti.py and update config/integrity.json."


def test_line_endings_do_not_look_like_tampering(tmp_path):
    unix, windows = tmp_path / "unix.py", tmp_path / "windows.py"
    unix.write_bytes(b"a = 1\nb = 2\n")
    windows.write_bytes(b"a = 1\r\nb = 2\r\n")
    assert sha256_for_file(unix) == sha256_for_file(windows)


def test_a_changed_file_still_fails(monkeypatch, tmp_path):
    (tmp_path / "code.py").write_text("a = 1\n", encoding="utf-8")
    config = tmp_path / "integrity.json"
    config.write_text(json.dumps({"files": {"code.py": sha256_for_file(tmp_path / "code.py")}}), encoding="utf-8")
    monkeypatch.setattr(checker, "BASE_DIR", tmp_path)
    monkeypatch.setattr(checker, "INTEGRITY_FILE", config)
    assert checker.verify_integrity()["ok"]
    (tmp_path / "code.py").write_text("a = 2\n", encoding="utf-8")
    assert checker.verify_integrity()["details"] == ["code.py"]
