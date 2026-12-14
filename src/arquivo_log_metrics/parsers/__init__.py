"""Log format parsers. Each turns one line into a record tuple (see `record.Record`) or a rejection reason."""

from typing import Protocol

from . import apache, caddy
from .clock import LocalClock

AUTO = "auto"
FORMATS = (*apache.FORMATS, caddy.FORMAT)
DETECT_LINES = 50


class Parser(Protocol):
    name: str
    fields: frozenset[str]
    """Optional record fields (see `record.OPTIONAL_FIELDS`) this format provides."""

    def parse(self, line: bytes) -> tuple | str: ...


def make_parser(name: str, clock: LocalClock, default_vhost: bytes | None = None) -> Parser:
    if name == caddy.FORMAT:
        return caddy.CaddyParser(clock, default_vhost)
    try:
        return apache.ApacheParser(apache.FORMATS[name], clock, default_vhost)
    except KeyError:
        raise ValueError(f"unknown log format {name!r}; known: {', '.join(FORMATS)}, {AUTO}") from None


def detect(sample: bytes, tz: str = "UTC") -> str | None:
    """The format of the first lines of `sample`, or None when no format parses them."""
    lines = [line for line in sample.split(b"\n", DETECT_LINES)[:DETECT_LINES] if line.strip()]
    if not lines:
        return None
    if lines[0].lstrip().startswith(b"{"):
        return caddy.FORMAT
    best, best_ok = None, 0
    for name in apache.FORMATS:  # most specific first, so it wins ties
        parser = make_parser(name, LocalClock(tz))
        ok = sum(1 for line in lines if not isinstance(parser.parse(line), str))
        if ok > best_ok:
            best, best_ok = name, ok
    return best
