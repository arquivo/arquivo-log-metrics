"""Timestamp conversion shared by the parsers.

Lines are bucketed by their own timestamp in the configured time zone (``YYYY-MM-DDTHH``), not by the name
of the file they came from. Conversions are cached: a day has at most 86 400 distinct timestamps, and each
appears on many lines.
"""

from datetime import UTC, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

MONTHS = {
    m: i
    for i, m in enumerate(
        (b"Jan", b"Feb", b"Mar", b"Apr", b"May", b"Jun", b"Jul", b"Aug", b"Sep", b"Oct", b"Nov", b"Dec"), 1
    )
}
CACHE_LIMIT = 300_000


class LocalClock:
    def __init__(self, tz: str):
        self.tz = ZoneInfo(tz)
        self._apache: dict[bytes, tuple[int, str] | None] = {}
        self._epoch: dict[int, str] = {}
        # Earliest and latest timestamp converted. Every distinct timestamp is converted at least once,
        # so these are the first and last timestamps of all lines seen.
        self.first: int | None = None
        self.last: int | None = None

    def _seen(self, epoch: int) -> None:
        if self.first is None or epoch < self.first:
            self.first = epoch
        if self.last is None or epoch > self.last:
            self.last = epoch

    def bucket(self, epoch: int) -> str:
        """Local ``YYYY-MM-DDTHH`` for a UTC epoch."""
        b = self._epoch.get(epoch)
        if b is None:
            if len(self._epoch) > CACHE_LIMIT:
                self._epoch.clear()
            b = self._epoch[epoch] = datetime.fromtimestamp(epoch, self.tz).strftime("%Y-%m-%dT%H")
            self._seen(epoch)
        return b

    def apache(self, t: bytes) -> tuple[int, str] | None:
        """``(epoch, bucket)`` for an Apache ``%t`` without brackets, e.g. ``03/Dec/2026:14:05:10 +0000``."""
        try:
            return self._apache[t]
        except KeyError:
            pass
        if len(self._apache) > CACHE_LIMIT:
            self._apache.clear()
        v = self._apache[t] = self._parse_apache(t)
        if v is not None:
            self._seen(v[0])
        return v

    def _parse_apache(self, t: bytes) -> tuple[int, str] | None:
        if len(t) != 26 or t[2:3] != b"/" or t[6:7] != b"/" or t[11:12] != b":" or t[20:21] != b" ":
            return None
        try:
            sign = {b"+": 1, b"-": -1}[t[21:22]]
            offset = timezone(sign * timedelta(hours=int(t[22:24]), minutes=int(t[24:26])))
            dt = datetime(
                int(t[7:11]),
                MONTHS[t[3:6]],
                int(t[0:2]),
                int(t[12:14]),
                int(t[15:17]),
                int(t[18:20]),
                tzinfo=offset,
            )
        except (KeyError, ValueError):
            return None
        epoch = int(dt.timestamp())
        return epoch, dt.astimezone(self.tz).strftime("%Y-%m-%dT%H")

    def iso(self, epoch: int | None) -> str | None:
        if epoch is None:
            return None
        return datetime.fromtimestamp(epoch, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
