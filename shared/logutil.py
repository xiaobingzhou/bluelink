"""Size-capped log writer shared by BlueLink client/server.

One active file plus one `.1` backup; each capped at ~1 MB, so a program
never keeps more than ~2 MB of logs. Failures are ignored so logging can
never take the app down.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

MAX_BYTES = 1_000_000


def append_log(path: Path, msg: str) -> str:
    """Append one timestamped line, rotating at MAX_BYTES. Returns the line."""
    line = f"{datetime.now():%Y-%m-%d %H:%M:%S} {msg}"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.stat().st_size >= MAX_BYTES:
            backup = path.with_name(path.name + ".1")
            backup.unlink(missing_ok=True)
            path.replace(backup)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass
    return line
