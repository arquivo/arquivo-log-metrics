"""Partial files: the counters of one input, as versioned JSON.

Compatibility rules:

- ``format_version`` covers the JSON structure. A reader accepts any version up to its own and refuses newer
  ones. New optional keys don't bump it, and readers ignore keys they don't know.
- ``scopes``, ``measured`` and ``measured_hourly`` list what the input was processed for. A metric missing
  from them is *not measured*, never zero. Zero counters are left out of ``days``.
"""

import json
import os
from collections.abc import Iterator
from pathlib import Path

FORMAT = "arquivo-log-metrics/partial"
FORMAT_VERSION = 1
SUFFIX = ".json"


class PartialError(ValueError):
    pass


def partial_path(partials_dir: str | Path, input_date: str | None, input_name: str) -> Path:
    """``<partials>/<YYYY>/<input name>.json``."""
    return Path(partials_dir) / (input_date[:4] if input_date else "undated") / f"{input_name}{SUFFIX}"


def write_partial(path: Path, data: dict) -> None:
    """Write to a temporary file and rename it, so a failure never leaves a truncated partial behind."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=1, sort_keys=True, ensure_ascii=False)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def check_writable(partials_dir: str | Path) -> None:
    """Fail early when partials can't be written to `partials_dir` (e.g. a read-only mount), instead of after
    mapping a whole input."""
    root = Path(partials_dir)
    try:
        root.mkdir(parents=True, exist_ok=True)
        probe = root / f".write-check.{os.getpid()}.tmp"
        probe.write_bytes(b"")
        probe.unlink()
    except OSError as e:
        raise PartialError(
            f"partials directory {root} is not writable ({e.strerror}); mount it read-write"
        ) from None


def read_partial(path: str | Path) -> dict:
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as e:
        raise PartialError(f"{path}: cannot read partial: {e}") from None
    if not isinstance(data, dict) or data.get("format") != FORMAT:
        raise PartialError(f"{path}: not an arquivo-log-metrics partial")
    version = data.get("format_version")
    if not isinstance(version, int) or version < 1:
        raise PartialError(f"{path}: invalid format_version {version!r}")
    if version > FORMAT_VERSION:
        raise PartialError(
            f"{path}: written with format_version {version}, this version reads up to {FORMAT_VERSION}; "
            "upgrade arquivo-log-metrics"
        )
    for key, default in (
        ("scopes", []),
        ("measured", []),
        ("measured_hourly", []),
        ("days", {}),
        ("input", {}),
    ):
        data.setdefault(key, default)
    return data


def iter_partial_paths(partials_dir: str | Path) -> Iterator[Path]:
    root = Path(partials_dir)
    if not root.is_dir():
        return
    for path in sorted(root.rglob(f"*{SUFFIX}")):
        if not path.name.startswith(".") and path.is_file():
            yield path
