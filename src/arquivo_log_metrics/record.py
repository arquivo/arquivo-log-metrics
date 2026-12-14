"""The normalised record every parser yields.

Parsers return plain tuples in the field order below (building a NamedTuple per line costs several times
more than a tuple, and `map` handles up to a billion lines per day). `Record` names the same fields for tests
and debugging: ``Record._make(parser.parse(line))``.

Text fields stay as ``bytes``: rules match on bytes, and nothing is decoded unless a rule needs it.
"""

from typing import NamedTuple


class Record(NamedTuple):
    ts: int
    """Request time, seconds since the epoch (UTC)."""
    bucket: str
    """Local day and hour the request belongs to, ``YYYY-MM-DDTHH`` in the configured time zone."""
    client_ip: bytes
    vhost: bytes | None
    method: bytes
    """Empty when the request line could not be split (e.g. Apache's ``"-"`` for a timed-out connection)."""
    path: bytes
    query: bytes | None
    status: int
    bytes_sent: int
    duration_us: int | None
    """None when the format doesn't log a duration."""
    user_agent: bytes
    referer: bytes
    block_reason: bytes | None
    """None when the format doesn't log the block reason, ``b""`` when the request was not blocked."""


(
    TS,
    BUCKET,
    CLIENT_IP,
    VHOST,
    METHOD,
    PATH,
    QUERY,
    STATUS,
    BYTES_SENT,
    DURATION_US,
    USER_AGENT,
    REFERER,
    BLOCK,
) = range(13)

# Optional fields a format may lack. A metric that needs a missing field is "not measured" for that input.
FIELD_DURATION = "duration_us"
FIELD_BLOCK = "block_reason"
OPTIONAL_FIELDS = (FIELD_DURATION, FIELD_BLOCK)
