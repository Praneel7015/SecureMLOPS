from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

import Detection.poisoning as poisoning
import training.dataset_scanner as scanner
from training.dataset_scanner import (
    collect_dataset_image_paths,
    evaluate_training_start,
    scan_dataset_for_poisoning,
)

_ARTIFACTS_DIR = Path(__file__).resolve().parent.parent / "Detection" / "security_models"
requires_poisoning_artifacts = pytest.mark.skipif(
    not all((_ARTIFACTS_DIR / name).is_file() for name in (
        "attacked_model_multi_attack.pth",
        "poisoning_detector.json",
        "detector_config.json",
    )),
    reason="Poisoning detector artifacts missing",
)


@pytest.fixture(autouse=True)
def reset_poisoning_state() -> None:
    poisoning.reset_poisoning_cache()
    yield
    poisoning.reset_poisoning_cache()


def test_collect_dataset_image_paths(tmp_path: Path) -> None:
    root = tmp_path / "dataset"
    cat = root / "cat"
    dog = root / "dog"
    cat.mkdir(parents=True)
    dog.mkdir(parents=True)
    (cat / "a.jpg").write_bytes(b"fake")
    (dog / "b.png").write_bytes(b"fake")
    (root / "classes.json").write_text('["cat","dog"]', encoding="utf-8")

    pairs = collect_dataset_image_paths(root)
    assert len(pairs) == 2
    assert pairs[0][0].startswith("cat/") or pairs[0][0].startswith("dog/")


@requires_poisoning_artifacts
def test_scan_dataset_for_poisoning(tmp_path: Path) -> None:
    from PIL import Image

    root = tmp_path / "dataset"
    cls = root / "apple"
    cls.mkdir(parents=True)
    for idx in range(3):
        Image.new("RGB", (96, 96), color=(idx * 40, 20, 10)).save(cls / f"img_{idx}.jpg")

    report = scan_dataset_for_poisoning(
        root,
        dataset_id="ds-test",
        owner="tester",
        source_name="sample.zip",
    )

    assert report["scan_status"] in {"completed", "unavailable"}
    assert report["images_scanned"] == 3
    assert "dataset_risk_level" in report
    assert "training_decision" in report
    assert "recommendation" in report


def test_evaluate_training_start_blocks_high_risk_dataset() -> None:
    dataset = {
        "dataset_id": "blocked-ds",
        "poisoning_scan": {
            "scan_available": True,
            "training_decision": "block",
            "allow_override": True,
            "recommendation": "Review flagged samples before training.",
            "dataset_risk_level": "HIGH",
            "suspicious_count": 5,
        },
    }
    allowed, message, _ = evaluate_training_start(dataset, security_override=False, owner="tester")
    assert allowed is False
    assert "Review" in message


def test_evaluate_training_start_allows_override() -> None:
    dataset = {
        "dataset_id": "blocked-ds",
        "poisoning_scan": {
            "scan_available": True,
            "training_decision": "block",
            "allow_override": True,
            "dataset_risk_level": "HIGH",
            "suspicious_count": 5,
        },
    }
    allowed, message, _ = evaluate_training_start(dataset, security_override=True, owner="tester")
    assert allowed is True
    assert "override" in message.lower()


@requires_poisoning_artifacts
def test_dataset_scan_mode_skips_inference_architecture_gate() -> None:
    import torch

    results = poisoning.evaluate_poisoning_batch(
        [torch.rand(3, 128, 128)],
        model_type="efficientnet-b0",
        scan_mode="dataset",
    )
    assert results[0]["poisoning_available"] is True


def test_runtime_optional_scan_mode_runs_without_architecture_gate() -> None:
    import torch

    results = poisoning.evaluate_poisoning_batch(
        [torch.rand(3, 128, 128)],
        model_type="efficientnet-b0",
        scan_mode="runtime_optional",
    )
    assert "poisoning_available" in results[0]


def _scan(monkeypatch: pytest.MonkeyPatch, root: Path, labels: list[str], truth: list[str], scores: list[float]) -> dict:
    """Scan a folder whose embeddings follow the true classes."""
    names = sorted(set(truth))
    rng = np.random.default_rng(1)
    paths = []
    vectors = {}
    for i, (label, actual) in enumerate(zip(labels, truth, strict=True)):
        path = root / label / f"{i:03}.png"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"image")
        paths.append(path)
        vectors[path] = np.eye(len(names))[names.index(actual)] * 8 + rng.normal(size=len(names))
    score = dict(zip(paths, scores, strict=True))

    def evaluate(items, *, scan_mode, collect_embeddings):
        collect_embeddings.append(np.stack([vectors[p] for p in items]))
        return [{"poisoning_available": True, "poisoning_probability": score[p]} for p in items]

    monkeypatch.setattr(scanner, "evaluate_poisoning_batch", evaluate)
    monkeypatch.setattr(scanner, "emit_event", lambda **_: None)
    return scan_dataset_for_poisoning(root, dataset_id="ds")


def test_one_confident_image_does_not_block(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    truth = ["cat", "dog"] * 50
    report = _scan(monkeypatch, tmp_path, truth, truth, [0.99] + [0.01] * 99)
    assert report["suspicious_count"] == 1
    assert report["training_decision"] == "allow"
    assert "1 low-severity" in report["recommendation"]

    report = _scan(monkeypatch, tmp_path, truth, truth, [0.99] * 10 + [0.01] * 90)
    assert report["training_decision"] == "block"


def test_flipped_labels_warn_and_are_listed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    truth = ["cat", "dog"] * 50
    clean = _scan(monkeypatch, tmp_path / "clean", truth, truth, [0.01] * 100)
    assert clean["label_check_available"] and clean["label_suspect_count"] == 0

    labels = ["dog" if i in (0, 2, 4, 6, 8) else name for i, name in enumerate(truth)]
    report = _scan(monkeypatch, tmp_path / "flipped", labels, truth, [0.01] * 100)
    listed = {(item["filename"], item["class_name"], item["suggested_class"]) for item in report["label_suspects"]}
    assert listed == {(f"{i:03}.png", "dog", "cat") for i in (0, 2, 4, 6, 8)}
    assert report["training_decision"] == "warn"
    assert evaluate_training_start({"poisoning_scan": report})[0] is True


@pytest.mark.parametrize(
    ("truth", "reason"),
    [(["cat"] * 40, "two classes"), (["cat", "dog"] * 10, "more than 15 images")],
)
def test_label_check_says_when_it_cannot_judge(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, truth: list[str], reason: str) -> None:
    report = _scan(monkeypatch, tmp_path, truth, truth, [0.01] * len(truth))
    assert report["label_check_available"] is False
    assert reason in report["label_check_message"]
