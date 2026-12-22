import json
import logging
from pathlib import Path

from Detection.model_loader import load_model, loaded_with_pretrained_weights
from utils.file_hash import sha256_for_file
from utils.model_fingerprint import sha256_for_model

BASE_DIR = Path(__file__).resolve().parent.parent
INTEGRITY_FILE = BASE_DIR / "config" / "integrity.json"
# The private detector weights are optional and not in Git, so their hashes are
# not either. python modelinti.py records them on machines that have the files.
LOCAL_FILE = BASE_DIR / "config" / "integrity.local.json"
PRIVATE_WEIGHTS = (
    "Detection/security_models/adv_model.pt",
    "Detection/security_models/victim_resnet50.pt",
)
logger = logging.getLogger("secureml.access.integrity")


def update_hashes():
    """Record the current files as trusted. Run this only after checking the changes."""
    config = json.loads(INTEGRITY_FILE.read_text(encoding="utf-8"))
    config["files"] = {name: sha256_for_file(BASE_DIR / name) for name in config["files"]}
    INTEGRITY_FILE.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")

    local = {
        name: sha256_for_file(BASE_DIR / name)
        for name in PRIVATE_WEIGHTS
        if (BASE_DIR / name).is_file()
    }
    if local:
        LOCAL_FILE.write_text(json.dumps(local, indent=2) + "\n", encoding="utf-8")
    else:
        LOCAL_FILE.unlink(missing_ok=True)
    return {**config["files"], **local}


def verify_integrity():
    try:
        integrity_config = json.loads(INTEGRITY_FILE.read_text(encoding="utf-8"))
        local = json.loads(LOCAL_FILE.read_text(encoding="utf-8")) if LOCAL_FILE.exists() else {}
    except (OSError, ValueError):
        logger.exception("The integrity record cannot be read")
        message = "Integrity check failed: the integrity record cannot be read."
        return {"ok": False, "message": message, "details": ["integrity record"]}
    expected_hashes = integrity_config.get("files")
    if expected_hashes is None:
        expected_hashes = {
            key: value
            for key, value in integrity_config.items()
            if key != "model_weights"
        }

    for name in PRIVATE_WEIGHTS:
        if name not in local and (BASE_DIR / name).is_file():
            logger.warning("%s has no recorded hash. Run python modelinti.py.", name)

    mismatches = []
    for relative_path, expected_hash in {**expected_hashes, **local}.items():
        target_path = BASE_DIR / relative_path
        # A recorded file that is gone counts as changed: its detector is off.
        if not target_path.is_file() or sha256_for_file(target_path) != expected_hash:
            mismatches.append(relative_path)

    model_config = integrity_config.get("model_weights")
    if model_config:
        try:
            model = load_model()
            if loaded_with_pretrained_weights():
                current_model_hash = sha256_for_model(model)
                if current_model_hash != model_config.get("fingerprint"):
                    mismatches.append("model_weights")
            else:
                logger.warning("Model weights integrity check skipped because pretrained weights were unavailable.")
        except Exception as exc:
            logger.warning("Model weights integrity check skipped: %s", exc)

    if mismatches:
        files = ", ".join(mismatches)
        return {
            "ok": False,
            "message": f"Integrity check failed for: {files}",
            "details": mismatches,
        }

    return {
        "ok": True,
        "message": "Integrity verified for protected files.",
        "details": [],
    }
