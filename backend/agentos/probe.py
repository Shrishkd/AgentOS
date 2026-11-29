"""Container health probes that never import the runtime.

Docker runs these every few seconds with a 4-second timeout. Importing the worker
and opening a database engine takes several seconds on a loaded host, so a probe
that does that times out and marks a working process unhealthy. Instead the
running process records how long it stays healthy, and the probe only reads it.
"""
import sys
from pathlib import Path
from time import time

MARKERS = {
    "worker": Path("/tmp/agentos-worker-ready"),
    "publisher": Path("/tmp/agentos-publisher-ready"),
}


def mark(path: Path, valid_seconds: float) -> None:
    """Record that the process is healthy for valid_seconds from now."""
    pending = path.with_name(path.name + ".tmp")
    pending.write_text(repr(time() + valid_seconds))
    pending.replace(path)  # A probe never reads a partially written deadline.


def clear(path: Path) -> None:
    path.unlink(missing_ok=True)


def healthy(path: Path) -> bool:
    try:
        return float(path.read_text()) > time()
    except (OSError, ValueError):
        return False


def main(argv: list[str]) -> int:
    return 0 if len(argv) == 1 and argv[0] in MARKERS and healthy(MARKERS[argv[0]]) else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
