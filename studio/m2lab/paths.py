"""One check for every file name that starts from something a person or another device sent."""

from __future__ import annotations

import os
from pathlib import Path


def inside(root: str | Path, *names: str) -> Path:
    """``root/names…`` as a full path, or ValueError when it would be ``root`` itself or leave it.

    ``root`` is resolved; a link at the end of the path is not, so callers can still see that it is one."""
    base = os.path.realpath(root)
    path = os.path.normpath(os.path.join(base, *names))
    if not path.startswith(base.rstrip(os.sep) + os.sep):
        raise ValueError("That name leads outside its folder.")
    return Path(path)
