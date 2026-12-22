import json
import logging
from datetime import datetime
from pathlib import Path

logger = logging.getLogger("secureml.storage")


def load_json(path):
    """Read a JSON object. A damaged file is set aside, so a save cannot erase it."""
    path = Path(path)
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except ValueError:
        pass
    copy = path.with_name(f"{path.name}.damaged-{datetime.now():%Y%m%d%H%M%S%f}")
    path.replace(copy)
    logger.error("%s was damaged and is now %s", path.name, copy.name)
    return {}
