"""Private file helpers for wx-lite (0600 files, atomic publish)."""
from __future__ import annotations

import contextlib
import os
import tempfile
from pathlib import Path
from typing import Iterator


@contextlib.contextmanager
def private_output(path: Path, mode: str = "wb") -> Iterator[object]:
    """Write a file with 0600 permissions, then atomically replace *path*."""
    if mode not in ("w", "wb", "wt"):
        raise ValueError(f"Unsupported private output mode: {mode!r}")
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    options = {"encoding": "utf-8"} if "b" not in mode else {}
    with tempfile.NamedTemporaryFile(mode, dir=path.parent, delete=False, **options) as output:
        temp_path = Path(output.name)
        try:
            yield output
            output.flush()
            fchmod = getattr(os, "fchmod", None)
            if fchmod is not None:
                fchmod(output.fileno(), 0o600)
            os.fsync(output.fileno())
            output.close()
            os.replace(temp_path, path)
        except BaseException:
            with contextlib.suppress(OSError):
                temp_path.unlink()
            raise


def write_json_atomic(path: Path, data: object, *, indent: int | None = 2) -> None:
    """Serialize JSON to a private file atomically."""
    import json

    with private_output(path, "w") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=indent)
        fh.write("\n")
