"""Writing a file whole or not at all (docs/cli-standard.md, "Running again")."""
import os
import tempfile
from pathlib import Path


def write_whole(path, text, mode=None):
    """Write TEXT to PATH through a temporary file beside it, made with MODE (or PATH's own, or 600 for a new
    file) and renamed over it: a crash leaves the old file whole, and a secret is never readable by others.
    A link stays a link. Not for a file a container mounts on its own: the rename gives it a new inode."""
    path = Path(os.path.realpath(path))
    path.parent.mkdir(parents=True, exist_ok=True)
    if mode is None:
        mode = path.stat().st_mode & 0o7777 if path.exists() else 0o600
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            os.fchmod(f.fileno(), mode)
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
