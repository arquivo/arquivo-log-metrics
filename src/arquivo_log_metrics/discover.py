"""Log files in a logs directory: their dates, missing days, and which ones need mapping."""

import fnmatch
import logging
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from .partial import FORMAT_VERSION, PartialError, partial_path, read_partial
from .rules import RULES_VERSION

log = logging.getLogger(__name__)

DATE_RE = re.compile(r"(?<!\d)(\d{4}-\d{2}-\d{2})(?!\d)")
IGNORED_SUFFIXES = (".json", ".tmp", ".part")


def file_date(name: str) -> str | None:
    """The first ``YYYY-MM-DD`` in a file name, e.g. ``logfile.2026-12-03.tar.gz`` → ``2026-12-03``."""
    for m in DATE_RE.finditer(name):
        try:
            return date.fromisoformat(m.group(1)).isoformat()
        except ValueError:
            continue
    return None


def mtime_iso(mtime: float) -> str:
    return datetime.fromtimestamp(int(mtime), UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass(frozen=True)
class LogFile:
    path: Path
    date: str
    size: int
    mtime: str


def list_logs(
    logs_dir: str | Path,
    since: date | None = None,
    until: date | None = None,
    pattern: str | None = None,
    exclude: Iterable[str] = (),
) -> list[LogFile]:
    """Dated files in `logs_dir` (not recursive), by date then name.

    `pattern` and `exclude` are shell-style patterns on the file name (``logfile.2026-*``): only files that
    match `pattern` and none of `exclude` are listed. Hidden and temporary files are skipped.
    """
    root = Path(logs_dir)
    if not root.is_dir():
        raise FileNotFoundError(f"logs directory not found: {root}")
    out = []
    for path in root.iterdir():
        if path.name.startswith(".") or path.name.endswith(IGNORED_SUFFIXES):
            continue
        if pattern and not fnmatch.fnmatchcase(path.name, pattern):
            continue
        if any(fnmatch.fnmatchcase(path.name, x) for x in exclude):
            continue
        d = file_date(path.name)
        if d is None or (since and d < since.isoformat()) or (until and d > until.isoformat()):
            continue
        try:
            st = path.stat()
        except OSError:
            continue
        if path.is_file():
            out.append(LogFile(path, d, st.st_size, mtime_iso(st.st_mtime)))
    return sorted(out, key=lambda f: (f.date, f.path.name))


def days(start: date, end: date) -> Iterator[date]:
    d = start
    while d <= end:
        yield d
        d += timedelta(days=1)


def check(
    logs_dir: str | Path, start: date, end: date, pattern: str | None = None, exclude: Iterable[str] = ()
) -> tuple[list[str], list[LogFile]]:
    """Days between `start` and `end` (inclusive) without a file, and empty files."""
    files = list_logs(logs_dir, start, end, pattern, exclude)
    present: dict[str, list[str]] = {}
    for f in files:
        present.setdefault(f.date, []).append(f.path.name)
    for d, names in present.items():
        if len(names) > 1:
            log.warning(
                "%s: several files, all are mapped and counted: %s (use --exclude to leave some out)",
                d,
                ", ".join(names),
            )
    missing = [d.isoformat() for d in days(start, end) if d.isoformat() not in present]
    return missing, [f for f in files if f.size == 0]


def day_ranges(dates: list[str]) -> list[tuple[str, str, int]]:
    """Consecutive ``YYYY-MM-DD`` dates as ``(first, last, count)``."""
    out: list[tuple[str, str, int]] = []
    for d in sorted(dates):
        if out and date.fromisoformat(d) - date.fromisoformat(out[-1][1]) == timedelta(days=1):
            out[-1] = (out[-1][0], d, out[-1][2] + 1)
        else:
            out.append((d, d, 1))
    return out


@dataclass(frozen=True)
class Pending:
    file: LogFile
    reason: str


def pending(
    logs_dir: str | Path,
    partials_dir: str | Path,
    since: date | None = None,
    until: date | None = None,
    *,
    outdated: bool = False,
    force: bool = False,
    config_sha256: str | None = None,
    pattern: str | None = None,
    exclude: Iterable[str] = (),
) -> list[Pending]:
    """Inputs whose partial is missing, unreadable or for a different version of the input.

    With `outdated`, also inputs whose partial predates the current rules, format or config (`config_sha256`).
    """
    out = []
    for f in list_logs(logs_dir, since, until, pattern, exclude):
        if force:
            out.append(Pending(f, "forced"))
            continue
        path = partial_path(partials_dir, f.date, f.path.name)
        if not path.exists():
            out.append(Pending(f, "no partial"))
            continue
        try:
            data = read_partial(path)
        except PartialError as e:
            log.warning("%s", e)
            out.append(Pending(f, "unreadable partial"))
            continue
        inp = data["input"]
        if inp.get("size") != f.size or inp.get("mtime") != f.mtime:
            out.append(Pending(f, "input changed"))
        elif outdated and data.get("rules_version", 0) < RULES_VERSION:
            out.append(Pending(f, f"rules version {data.get('rules_version')} < {RULES_VERSION}"))
        elif outdated and data["format_version"] < FORMAT_VERSION:
            out.append(Pending(f, f"format version {data['format_version']} < {FORMAT_VERSION}"))
        elif outdated and config_sha256 and data.get("config_sha256") != config_sha256:
            out.append(Pending(f, "config changed"))
    return out
