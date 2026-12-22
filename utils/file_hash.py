import hashlib
from pathlib import Path


def sha256_for_file(path):
    """Hash a source file. Windows and Linux line endings give the same result."""
    content = Path(path).read_bytes().replace(b"\r\n", b"\n")
    return hashlib.sha256(content).hexdigest()
