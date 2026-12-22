from __future__ import annotations

import json
import logging
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from PIL import Image
import torch

from training.config import (
    ALLOWED_IMAGE_EXTENSIONS,
    ALLOWED_IMAGE_FORMATS,
    MAX_CHECKPOINT_CLASSES,
    MAX_CHECKPOINT_IMAGE_SIZE,
    MAX_DATASET_EXTRACTED_BYTES,
    MAX_DATASET_UPLOAD_BYTES,
    MAX_IMAGE_COUNT,
    MAX_IMAGE_SIDE,
    MAX_MODEL_UPLOAD_BYTES,
    SUPPORTED_MODELS,
)

logger = logging.getLogger("secureml.training")


@dataclass
class DatasetValidationResult:
    ok: bool
    message: str
    dataset_dir: Path | None = None
    class_names: list[str] | None = None
    image_count: int = 0
    class_distribution: dict[str, int] | None = None
    issues: list[str] | None = None


def _zip_problem(zip_file: zipfile.ZipFile, target_dir: Path) -> str | None:
    """Check paths and sizes before anything is unpacked."""
    root = target_dir.resolve()
    for member in zip_file.infolist():
        entry_path = PurePosixPath(member.filename)
        if entry_path.is_absolute() or ".." in entry_path.parts:
            return "ZIP contains unsafe paths."
        resolved = (target_dir / entry_path.as_posix()).resolve()
        if root not in resolved.parents and resolved != root:
            return "ZIP path traversal attempt detected."
    members = _dataset_members(zip_file)
    if sum(member.file_size for member in members) > MAX_DATASET_EXTRACTED_BYTES:
        return "Dataset is too large when unpacked."
    # Folders and classes.json count too, so leave some room.
    if len(members) > 2 * MAX_IMAGE_COUNT:
        return "Dataset exceeds maximum image count."
    return None


def _dataset_members(zip_file: zipfile.ZipFile) -> list[zipfile.ZipInfo]:
    """Other files, such as those that macOS adds, are never unpacked."""
    return [m for m in zip_file.infolist() if m.filename.startswith("dataset/")]


def _read_classes(classes_path: Path, folder_classes: list[str]) -> tuple[list[str], str | None]:
    """Return the class names, or an empty list and the problem."""
    try:
        data = json.loads(classes_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return [], "classes.json is malformed."

    classes = data.get("classes") if isinstance(data, dict) else None
    if not isinstance(classes, list) or not all(isinstance(c, str) and c.strip() for c in classes):
        return [], "classes.json must contain a non-empty 'classes' list of strings."

    normalized = [c.strip() for c in classes]
    if len(normalized) != len(set(normalized)):
        return [], "classes.json contains duplicate class names."
    if sorted(normalized) != sorted(folder_classes):
        return [], "classes.json does not match dataset folder names."
    return normalized, None


def validate_dataset_zip(zip_path: Path, extract_dir: Path) -> DatasetValidationResult:
    if not zip_path.exists():
        return DatasetValidationResult(ok=False, message="Dataset ZIP not found.")

    if zip_path.stat().st_size > MAX_DATASET_UPLOAD_BYTES:
        return DatasetValidationResult(ok=False, message="Dataset ZIP exceeds the 600 MB limit.")

    extract_dir.mkdir(parents=True, exist_ok=True)

    try:
        with zipfile.ZipFile(zip_path, "r") as zip_file:
            problem = _zip_problem(zip_file, extract_dir)
            if problem:
                return DatasetValidationResult(ok=False, message=problem)
            zip_file.extractall(extract_dir, _dataset_members(zip_file))
    except Exception:
        # Encrypted, damaged and oddly named entries all raise different errors.
        logger.exception("Could not unpack a dataset")
        return DatasetValidationResult(ok=False, message="Uploaded ZIP is corrupted or invalid.")

    dataset_root = extract_dir / "dataset"
    if not dataset_root.exists() or not dataset_root.is_dir():
        return DatasetValidationResult(ok=False, message="ZIP must contain a top-level 'dataset/' folder.")

    classes_path = dataset_root / "classes.json"
    if not classes_path.exists():
        return DatasetValidationResult(ok=False, message="classes.json is missing in dataset root.")

    class_dirs = [p for p in dataset_root.iterdir() if p.is_dir()]
    class_names = sorted([p.name for p in class_dirs])
    if not class_names:
        return DatasetValidationResult(ok=False, message="Dataset contains no class folders.")

    image_count = 0
    class_distribution: dict[str, int] = {}
    issues: list[str] = []

    for class_dir in class_dirs:
        files = [p for p in class_dir.iterdir() if p.is_file()]
        if not files:
            return DatasetValidationResult(ok=False, message=f"Class folder '{class_dir.name}' is empty.")
        class_distribution[class_dir.name] = len(files)
        for file_path in files:
            if file_path.suffix.lower() not in ALLOWED_IMAGE_EXTENSIONS:
                return DatasetValidationResult(ok=False, message=f"Unsupported file type in '{class_dir.name}'.")
            try:
                with Image.open(file_path, formats=ALLOWED_IMAGE_FORMATS) as img:
                    img.verify()
                with Image.open(file_path, formats=ALLOWED_IMAGE_FORMATS) as img:
                    if max(img.size) > MAX_IMAGE_SIDE:
                        return DatasetValidationResult(
                            ok=False,
                            message=f"Image '{file_path.name}' exceeds max resolution {MAX_IMAGE_SIDE}px.",
                        )
            except Exception:
                return DatasetValidationResult(ok=False, message=f"Corrupt or not a JPG or PNG image: {file_path.name}.")
            image_count += 1

    if image_count == 0:
        return DatasetValidationResult(ok=False, message="Dataset contains no images.")
    if image_count > MAX_IMAGE_COUNT:
        return DatasetValidationResult(ok=False, message="Dataset exceeds maximum image count.")

    for item in dataset_root.rglob("*"):
        if item.is_dir():
            continue
        rel = item.relative_to(dataset_root)
        if len(rel.parts) > 2:
            return DatasetValidationResult(ok=False, message="Nested folder structures are not supported.")

    validated_classes, problem = _read_classes(classes_path, class_names)
    if problem:
        return DatasetValidationResult(ok=False, message=problem)

    return DatasetValidationResult(
        ok=True,
        message="Dataset validated successfully.",
        dataset_dir=dataset_root,
        class_names=validated_classes,
        image_count=image_count,
        class_distribution=class_distribution,
        issues=issues,
    )


def validate_training_config(config: dict[str, Any]) -> tuple[bool, str, dict[str, Any]]:
    try:
        cleaned = {
            "epochs": int(config.get("epochs", 5)),
            "batch_size": int(config.get("batch_size", 16)),
            "learning_rate": float(config.get("learning_rate", 0.001)),
            "freeze_backbone": bool(config.get("freeze_backbone", False)),
            "model_type": str(config.get("model_type", "efficientnet-b0")).strip().lower(),
            "seed": int(config.get("seed", 42)),
        }
    except (TypeError, ValueError, OverflowError):
        return False, "Training settings must be numbers.", {}

    if cleaned["epochs"] < 1 or cleaned["epochs"] > 50:
        return False, "Epoch count out of bounds.", cleaned
    if cleaned["batch_size"] < 1 or cleaned["batch_size"] > 256:
        return False, "Batch size out of bounds.", cleaned
    # Written this way round, the test also refuses NaN.
    if not 1e-6 <= cleaned["learning_rate"] <= 1e-1:
        return False, "Learning rate out of bounds.", cleaned
    if not 0 <= cleaned["seed"] < 2**63:
        return False, "Seed out of bounds.", cleaned

    if cleaned["model_type"] not in SUPPORTED_MODELS:
        return False, "Unsupported model type.", cleaned

    return True, "OK", cleaned


def validate_checkpoint_structure(checkpoint: dict[str, Any]) -> tuple[bool, str]:
    required = {
        "model_state_dict",
        "class_names",
        "model_type",
        "image_size",
        "num_classes",
        "metrics",
        "created_at",
    }

    if not isinstance(checkpoint, dict):
        return False, "Checkpoint payload is not a dictionary."

    missing = required - checkpoint.keys()
    if missing:
        return False, f"Checkpoint missing keys: {', '.join(sorted(missing))}."

    model_type = str(checkpoint.get("model_type", "")).lower()
    if model_type not in SUPPORTED_MODELS:
        return False, "Checkpoint model type is not supported."

    class_names = checkpoint.get("class_names")
    if not isinstance(class_names, list) or not all(isinstance(c, str) for c in class_names):
        return False, "Checkpoint class_names must be a list of strings."

    num_classes = checkpoint.get("num_classes")
    if not isinstance(num_classes, int) or num_classes != len(class_names):
        return False, "Checkpoint num_classes does not match class_names length."
    if num_classes > MAX_CHECKPOINT_CLASSES:
        return False, "Checkpoint has too many classes."

    image_size = checkpoint.get("image_size")
    if not isinstance(image_size, int) or not 0 < image_size <= MAX_CHECKPOINT_IMAGE_SIZE:
        return False, "Checkpoint image_size is invalid."

    return True, "Checkpoint is valid."


def safe_load_checkpoint(file_path: Path, device: torch.device) -> tuple[bool, str, dict[str, Any] | None]:
    """
    Load a checkpoint without running code from it.
    Returns (ok, message, checkpoint_dict).
    """
    try:
        # torch.save does not compress, so only a crafted file grows when it is read.
        if zipfile.is_zipfile(file_path):
            with zipfile.ZipFile(file_path) as archive:
                if sum(entry.file_size for entry in archive.infolist()) > MAX_MODEL_UPLOAD_BYTES:
                    return False, "Failed to load checkpoint: it is too large when unpacked.", None
        checkpoint = torch.load(file_path, map_location=device, weights_only=True)
    except Exception:
        logger.exception("Could not load a checkpoint")
        return False, "Failed to load checkpoint: the file is damaged or not a plain PyTorch checkpoint.", None

    ok, message = validate_checkpoint_structure(checkpoint)
    if not ok:
        return False, message, None

    return True, "Checkpoint loaded.", checkpoint
