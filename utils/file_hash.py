import hashlib
from pathlib import Path

TEXT_SUFFIXES = {".py", ".json"}


def sha256_for_file(path):
    """Hash a file. Windows and Linux line endings of text files give the same result."""
    content = Path(path).read_bytes()
    if Path(path).suffix in TEXT_SUFFIXES:
        content = content.replace(b"\r\n", b"\n")
    return hashlib.sha256(content).hexdigest()
