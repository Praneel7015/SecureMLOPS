"""The photo check reads the original file and never hides that it could not run."""

import json
from pathlib import Path

import pytest
import torch
from PIL import Image

import app as flask_app
from Detection import adversarial

PHOTO = Path(__file__).parent.parent / "images" / "goofytails.jpeg"


@pytest.fixture
def pack(tmp_path, monkeypatch):
    """A small pack that gives every section the two chosen scores."""
    monkeypatch.setattr(adversarial, "FOLDER", tmp_path)

    def save(everywhere, sticker, **settings):
        model = adversarial.Detector()
        torch.nn.init.zeros_(model.head[-1].weight)
        model.head[-1].bias.data = torch.tensor([everywhere, sticker])
        torch.save(model.state_dict(), tmp_path / adversarial.WEIGHTS)
        limits = {"side": 32, "sections": 4, "threshold": 0.5, "sticker_threshold": 0.5}
        (tmp_path / adversarial.SETTINGS).write_text(json.dumps(limits | settings))
        adversarial.load.cache_clear()

    yield save
    adversarial.load.cache_clear()


@pytest.fixture
def photo(tmp_path):
    path = tmp_path / "photo.png"
    Image.new("RGB", (40, 90), "red").save(path)
    return path


def test_the_shipped_detector_passes_an_ordinary_photo():
    result = adversarial.is_adversarial(PHOTO)
    assert result["available"] and not result["flag"] and not result["reasons"]


@pytest.mark.parametrize(
    ("scores", "reason"),
    [((1.0, 0.0), adversarial.FOUND), ((0.0, 1.0), adversarial.STICKER)],
)
def test_both_scores_raise_an_alarm(pack, photo, scores, reason):
    pack(*scores)
    result = adversarial.is_adversarial(photo)
    assert result["flag"] and result["reasons"] == [reason]


def test_scores_under_the_levels_pass(pack, photo):
    pack(0.0, 0.0)
    result = adversarial.is_adversarial(photo)
    assert result["available"] and not result["flag"]


def test_a_small_photo_is_not_called_clean(pack, photo):
    pack(0.0, 0.0, side=64)
    result = adversarial.is_adversarial(photo)
    assert not result["available"] and result["reasons"] == [adversarial.TOO_SMALL]


@pytest.mark.parametrize("level", [float("nan"), 1000.0, "0.5", None])
def test_a_broken_level_never_reads_as_a_pass(pack, photo, level):
    pack(0.0, 0.0, threshold=level)
    result = adversarial.is_adversarial(photo)
    assert not result["available"] and result["reasons"] == [adversarial.UNAVAILABLE]


def test_a_missing_detector_never_reads_as_a_pass(tmp_path, monkeypatch, photo):
    monkeypatch.setattr(adversarial, "FOLDER", tmp_path)
    assert not adversarial.is_adversarial(photo)["available"]


def test_sections_cover_the_photo_at_full_size():
    pixels = torch.arange(3 * 100 * 200).reshape(3, 100, 200)
    parts = adversarial.sections(pixels, 50, 48)
    assert parts.shape == (8, 3, 50, 50)
    assert parts[0, 0, 0, 0] == 0 and parts[-1, -1, -1, -1] == pixels[-1, -1, -1]
    assert len(adversarial.sections(pixels, 50, 3)) == 3


@pytest.mark.parametrize(
    ("result", "decision"),
    [
        ({"adversarial": True, "adversarial_available": True}, "fail"),
        ({"adversarial": False, "adversarial_available": True}, "pass"),
        ({"adversarial": False, "adversarial_available": False}, "warn"),
    ],
)
def test_the_log_says_when_a_photo_was_not_checked(result, decision):
    logs = flask_app._build_audit({"detection": result, "status": "allowed"})
    entry = next(log for log in logs if log["stage"] == "ADVERSARIAL")
    assert entry["decision"] == decision
