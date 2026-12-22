import json
import logging
import uuid
from pathlib import Path

from telemetry.events import emit_inference_event

logger = logging.getLogger("secureml.security")


class LineFormatter(logging.Formatter):
    """Start every record on its own line, and mark all lines that continue one.

    Without the mark, a line break in a user name could imitate another record.
    """

    def format(self, record):
        text = super().format(record)
        # JSON records carry their own time, and clear.py reads them back.
        if not text.startswith("{"):
            text = f"{self.formatTime(record)} {record.levelname} {text}"
        return "\n| ".join(text.splitlines())


def one_line(value):
    """Remove line breaks from user text before it is logged."""
    text = str(value).replace("\r", " ").replace("\n", " ")
    return "".join(c if c.isprintable() else "?" for c in text)


def configure_logging(log_path):
    Path(log_path).parent.mkdir(parents=True, exist_ok=True)
    handler = logging.FileHandler(log_path, encoding="utf-8")
    handler.setFormatter(LineFormatter())
    logging.basicConfig(level=logging.INFO, handlers=[handler])


def log_security_event(username, result):
    payload = {
        "user": username,
        "status": result.get("status"),
        "risk_level": result.get("risk_level"),
        "decision_reason": result.get("decision_reason"),
        "prediction": result.get("prediction"),
        "model_source": result.get("model_source"),
        "model_name": result.get("model_name"),
        "model_type": result.get("model_type"),
        "checkpoint_loaded": result.get("checkpoint_loaded"),
        "drift_score": result.get("drift_score"),
        "drift_severity": result.get("drift_severity"),
        "drift_status": result.get("drift_status"),
        "runtime_poison_suspicion": result.get("runtime_poison_suspicion"),
        "runtime_poison_probability": result.get("runtime_poison_probability"),
        "timestamp": result.get("timestamp"),
        "filename": result.get("filename"),
    }
    logging.info(json.dumps(payload))

    # Attach session correlation ID for traceability
    if not result.get("session_id"):
        result["session_id"] = uuid.uuid4().hex[:12]

    try:
        emit_inference_event(result, username=username)
    except Exception as exc:
        logger.exception("Telemetry emit failed: %s", exc)
